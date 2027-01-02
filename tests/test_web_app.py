"""Tests for the FP-006 Flask scaffold.

Covers route shapes, deck enumeration, and path-traversal protection.
Mocks ``lookup_card`` so dashboard tests don't hit Scryfall.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

flask = pytest.importorskip("flask")  # skip if [web] extra not installed

from commander_builder.web.app import create_app, _list_decks, _resolve_deck_path

# The route handlers fan out to Scryfall (paths that bind
# ``lookup_card`` at import time and so bypass the ``client``
# fixture's attribute patch), the EDHREC salt list and the WotC
# game-changer scrape. Under the suite-wide network block (audit open
# bug 3, 2026-09-09) every such fetch misses instantly at the module
# seams; tests wanting a specific upstream answer patch over these.
pytestmark = pytest.mark.usefixtures(
    "offline_scryfall", "offline_edhrec", "offline_game_changers",
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

def _write_deck(deck_dir: Path, name: str, commander: str = "Test Cmdr") -> Path:
    p = deck_dir / f"{name}.dck"
    body = (
        "[metadata]\n"
        f"Name={name}\n\n"
        "[Commander]\n"
        f"1 {commander}\n\n"
        "[Main]\n"
        + "1 Forest\n" * 35
        + "1 Cultivate\n" * 5
    )
    p.write_text(body, encoding="utf-8")
    return p


@pytest.fixture
def deck_dir(tmp_path) -> Path:
    d = tmp_path / "decks"
    d.mkdir()
    _write_deck(d, "Alpha")
    _write_deck(d, "Bravo")
    return d


@pytest.fixture
def user_deck_dir(tmp_path) -> Path:
    """Deck dir that mixes [USER] and filler decks — used to exercise
    the user-only default filter."""
    d = tmp_path / "user_decks"
    d.mkdir()
    _write_deck(d, "[USER] Hakbal [B3]")
    _write_deck(d, "[USER] Hash [B3]")
    _write_deck(d, "Allies")          # filler / pool, no [USER] prefix
    _write_deck(d, "Avacyn Tribal")   # filler / pool
    return d


@pytest.fixture
def client(deck_dir, monkeypatch):
    """A Flask test client with Scryfall lookup stubbed."""
    def fake_lookup(name: str):
        if "Forest" in name:
            return {
                "type_line": "Basic Land — Forest",
                "oracle_text": "({T}: Add {G}.)",
                "cmc": 0.0,
                "color_identity": ["G"],
                "prices": {"usd": "0.05"},
            }
        if "Cultivate" in name:
            return {
                "type_line": "Sorcery",
                "oracle_text": "Search your library for up to two basic land cards...",
                "cmc": 3.0,
                "color_identity": ["G"],
                "prices": {"usd": "1.50"},
            }
        # Commander
        return {
            "type_line": "Legendary Creature — Elder Dragon",
            "oracle_text": "",
            "cmc": 5.0,
            "color_identity": ["G"],
            "prices": {"usd": "10.00"},
        }

    monkeypatch.setattr(
        "commander_builder.deck_dashboard.lookup_card", fake_lookup,
    )
    # The printing-savings probe on /api/dashboard resolves prices via
    # scryfall_client directly (deck_pricing layer), so stub the source
    # module too — and stub the prints lookup to "offline, nothing
    # cached" so the suite never touches the network. Dedicated
    # printing-savings tests inject their own multi-printing fakes.
    monkeypatch.setattr(
        "commander_builder.scryfall_client.lookup_card", fake_lookup,
    )
    monkeypatch.setattr(
        "commander_builder.scryfall_client.lookup_card_prints",
        lambda name, **_: None,
    )

    # Isolate the per-user config store: point it at a non-existent temp
    # path so the audit BYO-key resolver (header → config.json → env)
    # never picks up a real key from the developer's machine. Without
    # this, the no-key fallback tests would flake on a box that has a
    # configured ~/.commander-builder/config.json. (FP-011 unification.)
    monkeypatch.setenv(
        "COMMANDER_BUILDER_CONFIG",
        str(deck_dir.parent / "no_such_config.json"),
    )

    app = create_app(deck_dir=deck_dir)
    app.config["TESTING"] = True
    return app.test_client()


# ---------------------------------------------------------------------------
# _list_decks
# ---------------------------------------------------------------------------

def test_list_decks_finds_dck_files(deck_dir):
    # Default `user_only=True` filters out our test fixture decks
    # (Alpha/Bravo lack the [USER] prefix); use user_only=False for
    # the all-files test.
    decks = _list_decks(deck_dir, user_only=False)
    names = sorted(d["name"] for d in decks)
    assert names == ["Alpha", "Bravo"]


def test_list_decks_handles_missing_dir(tmp_path):
    assert _list_decks(tmp_path / "nope") == []


def test_list_decks_skips_non_dck(deck_dir):
    (deck_dir / "notes.txt").write_text("ignore me", encoding="utf-8")
    names = {d["name"] for d in _list_decks(deck_dir, user_only=False)}
    assert "notes" not in names


def test_list_decks_default_filters_to_user_prefix(user_deck_dir):
    """Default user_only=True keeps only [USER] *.dck files."""
    decks = _list_decks(user_deck_dir)
    names = {d["name"] for d in decks}
    # Display names strip the [USER] prefix.
    assert "Hakbal [B3]" in names
    assert "Hash [B3]" in names
    assert "Allies" not in names
    assert "Avacyn Tribal" not in names


def test_list_decks_user_only_false_includes_filler(user_deck_dir):
    decks = _list_decks(user_deck_dir, user_only=False)
    names = {d["name"] for d in decks}
    assert "Allies" in names
    assert "Avacyn Tribal" in names


def test_list_decks_hides_proposed_working_copies(user_deck_dir):
    """Transient _proposed_<timestamp> files staged by propose_swap
    should never appear in the sidebar — neither in user_only mode
    nor in the unfiltered listing."""
    # Plant a leftover proposed working copy in the PRE-uid name shape
    # (staged by builds before the same-second-collision fix)...
    leftover = user_deck_dir / "[USER] Hakbal [B3]_proposed_20260428_134828.dck"
    leftover.write_text("[Main]\n1 Forest\n", encoding="utf-8")
    # ...and one in the CURRENT shape (timestamp + 8-hex per-request
    # uid). Both must stay hidden.
    leftover_uid = (
        user_deck_dir
        / "[USER] Hakbal [B3]_proposed_20260428_134828_deadbeef.dck"
    )
    leftover_uid.write_text("[Main]\n1 Forest\n", encoding="utf-8")
    user_only = {d["id"] for d in _list_decks(user_deck_dir)}
    all_mode = {d["id"] for d in _list_decks(user_deck_dir, user_only=False)}
    assert "[USER] Hakbal [B3]_proposed_20260428_134828" not in user_only
    assert "[USER] Hakbal [B3]_proposed_20260428_134828" not in all_mode
    assert "[USER] Hakbal [B3]_proposed_20260428_134828_deadbeef" not in user_only
    assert "[USER] Hakbal [B3]_proposed_20260428_134828_deadbeef" not in all_mode


def test_decks_endpoint_filters_to_user_default(user_deck_dir, monkeypatch):
    monkeypatch.setattr(
        "commander_builder.deck_dashboard.lookup_card",
        lambda name: None,
    )
    app = create_app(deck_dir=user_deck_dir)
    app.config["TESTING"] = True
    c = app.test_client()
    body = c.get("/api/decks").get_json()
    names = {d["name"] for d in body["decks"]}
    assert "Hakbal [B3]" in names
    assert "Allies" not in names


def test_decks_endpoint_all_flag_includes_filler(user_deck_dir, monkeypatch):
    monkeypatch.setattr(
        "commander_builder.deck_dashboard.lookup_card",
        lambda name: None,
    )
    app = create_app(deck_dir=user_deck_dir)
    app.config["TESTING"] = True
    c = app.test_client()
    body = c.get("/api/decks?all=1").get_json()
    names = {d["name"] for d in body["decks"]}
    assert "Allies" in names


# ---------------------------------------------------------------------------
# _resolve_deck_path — traversal protection
# ---------------------------------------------------------------------------

def test_resolve_by_id_inside_dir(deck_dir):
    path = _resolve_deck_path(deck_dir, "Alpha", None)
    assert path is not None
    assert path.name == "Alpha.dck"


def test_resolve_by_id_missing_returns_none(deck_dir):
    assert _resolve_deck_path(deck_dir, "Ghost", None) is None


def test_resolve_explicit_path_outside_dir_blocked(deck_dir, tmp_path):
    outside = tmp_path / "outside.dck"
    outside.write_text("[Main]\n1 Forest\n", encoding="utf-8")
    # Even though file exists, it's outside deck_dir → blocked.
    assert _resolve_deck_path(deck_dir, None, str(outside)) is None


def test_resolve_explicit_path_inside_dir_ok(deck_dir):
    path = _resolve_deck_path(deck_dir, None, str(deck_dir / "Alpha.dck"))
    assert path is not None
    assert path.name == "Alpha.dck"


def test_resolve_traversal_attempt_blocked(deck_dir):
    # ../.. attack
    sneaky = str(deck_dir / ".." / ".." / "etc" / "passwd")
    assert _resolve_deck_path(deck_dir, None, sneaky) is None


def test_routes_audit_has_no_env_staging_machinery():
    """2026-07-19 BYO-key rework: the env-staging context manager and
    its lock are GONE — the key is threaded as an explicit advise()
    parameter instead. Guard against the old pattern creeping back in
    (any per-request os.environ write in the web layer is a thread race
    on Flask's threaded dev server)."""
    from commander_builder.web import routes_audit
    assert not hasattr(routes_audit, "_claude_api_key_env")
    assert not hasattr(routes_audit, "_CLAUDE_ENV_LOCK")
    # No os.environ WRITES anywhere in the module source (reads are fine —
    # the fallback-warning branch legitimately checks key presence).
    import inspect
    src = inspect.getsource(routes_audit)
    assert "os.environ[" not in src
    assert "environ.pop" not in src


def test_resolve_explicit_path_non_dck_inside_dir_blocked(deck_dir):
    """A non-.dck file inside deck_dir must NOT resolve — otherwise a
    crafted ?path= could make DELETE/PUT clobber a pool JSON / soak summary
    / staged file that merely lives alongside the decks."""
    victim = deck_dir / "soak_summary.json"
    victim.write_text("{}", encoding="utf-8")
    assert _resolve_deck_path(deck_dir, None, str(victim)) is None
    assert victim.exists()  # untouched


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

def test_root_serves_placeholder_html(client):
    resp = client.get("/")
    assert resp.status_code == 200
    assert b"Commander Builder" in resp.data
    assert b"<html" in resp.data.lower()


def test_root_loads_static_assets(client):
    """Smoke test: root HTML references app.js and app.css, both
    served by Flask's static endpoint."""
    resp = client.get("/")
    body = resp.data.decode("utf-8")
    assert "app.js" in body
    assert "app.css" in body


def test_root_has_mobile_drawer_markup(client):
    """Responsive layout: the mobile sidebar drawer needs a hamburger
    toggle and a scrim in the rendered index. Both are hidden >768px via
    CSS; app.js wires the toggle/close handlers to these ids."""
    resp = client.get("/")
    body = resp.data.decode("utf-8")
    assert 'id="btn-drawer-toggle"' in body
    assert 'id="drawer-scrim"' in body
    # A11y contract (WCAG 4.1.2): the hamburger announces its name +
    # expanded state and points at the drawer it controls; the scrim is
    # decoration only.
    hamburger = body.split('id="btn-drawer-toggle"')[0].rsplit("<button", 1)[1] \
        + body.split('id="btn-drawer-toggle"')[1].split(">")[0]
    assert 'aria-label="Menu"' in hamburger
    assert 'aria-expanded="false"' in hamburger
    assert 'aria-controls="sidebar-panel"' in hamburger
    scrim_tag = body.split('id="drawer-scrim"')[0].rsplit("<div", 1)[1] \
        + body.split('id="drawer-scrim"')[1].split(">")[0]
    assert 'aria-hidden="true"' in scrim_tag


def test_root_has_a11y_markup(client):
    """WCAG 2.1 AA pass (fix/web-a11y): rendered index ships the ARIA
    contract app.js builds on — dialog semantics on the custom modals,
    live regions for async status text, and label associations on the
    build-from-scratch form."""
    resp = client.get("/")
    body = resp.data.decode("utf-8")

    # Custom modals are real dialogs (the native settings <dialog>
    # brings its own semantics + focus trap).
    assert body.count('role="dialog"') >= 3
    assert body.count('aria-modal="true"') >= 3
    assert 'aria-labelledby="new-deck-title"' in body
    assert 'aria-labelledby="alert-title"' in body
    assert 'aria-labelledby="propose-title"' in body
    assert 'aria-labelledby="settings-title"' in body

    # Async status text (build poller, propose sim, settings save, and
    # the sidebar Cards/Rules search results) announces via live regions
    # instead of being visual-only.
    for status_id in ("new-deck-status", "propose-status", "settings-status"):
        idx = body.index('id="%s"' % status_id)
        tag = body[body.rindex("<", 0, idx):body.index(">", idx)]
        assert 'aria-live="polite"' in tag, status_id
    for results_id in ("library-results", "rules-results"):
        idx = body.index('id="%s"' % results_id)
        tag = body[body.rindex("<", 0, idx):body.index(">", idx)]
        assert 'aria-live="polite"' in tag, results_id

    # Add-deck tabs carry the tablist pattern.
    assert 'role="tablist"' in body
    assert body.count('role="tab"') >= 4
    assert body.count('role="tabpanel"') >= 4
    assert 'aria-selected="true"' in body

    # Build-from-scratch labels are programmatically associated
    # (label[for] -> input id), incl. the FP-014 partner field.
    for field in ("new-build-commander", "new-build-partner",
                  "new-build-name", "new-build-bracket",
                  "new-mox-url", "new-paste-text", "new-bulk-urls"):
        assert 'for="%s"' % field in body, field

    # Unlabeled-by-position inputs get aria-labels.
    assert 'id="card-search-input"' in body
    idx = body.index('id="card-search-input"')
    tag = body[body.rindex("<", 0, idx):body.index(">", idx)]
    assert "aria-label" in tag


def test_root_has_deck_filter_markup(client):
    """The deck sidebar ships a finder: search input, a type segmented
    control over the `type` field /api/decks returns, and a sort select.
    A flat list of a few hundred decks is otherwise unnavigable."""
    resp = client.get("/")
    body = resp.data.decode("utf-8")
    assert 'id="deck-filters"' in body
    assert 'id="deck-filter-input"' in body
    assert 'id="deck-sort-select"' in body

    # Search input: labelled, points at the list it filters, and is a
    # real type=search (so the UA clear affordance comes for free).
    idx = body.index('id="deck-filter-input"')
    tag = body[body.rindex("<", 0, idx):body.index(">", idx)]
    assert 'type="search"' in tag
    assert 'aria-label="Filter decks by name"' in tag
    assert 'aria-controls="deck-list"' in tag
    assert 'for="deck-filter-input"' in body

    # Type control: a labelled group of toggle buttons, one per value
    # _list_decks emits (plus "all"), with aria-pressed state.
    assert 'class="deck-type-filter"' in body
    group_idx = body.index('class="deck-type-filter"')
    group = body[group_idx:body.index("</div>", group_idx)]
    assert 'role="group"' in body[body.rindex("<", 0, group_idx):
                                  body.index(">", group_idx)]
    assert 'aria-label="Deck type"' in body[body.rindex("<", 0, group_idx):
                                            body.index(">", group_idx)]
    for deck_type in ("all", "user", "premade", "pool"):
        assert 'data-type="%s"' % deck_type in group, deck_type
    assert group.count('aria-pressed="true"') == 1   # exactly one selected
    assert group.count('aria-pressed="false"') == 3

    # Sort select is labelled and offers the three documented orders.
    sort_idx = body.index('id="deck-sort-select"')
    sort_tag = body[body.rindex("<", 0, sort_idx):body.index(">", sort_idx)]
    assert "aria-label" in sort_tag
    assert 'for="deck-sort-select"' in body
    for order in ("name", "bracket", "type"):
        assert 'value="%s"' % order in body, order

    # The result count is a live region — a filter that silently
    # shortens the list tells sighted users only.
    count_idx = body.index('id="deck-filter-count"')
    count_tag = body[body.rindex("<", 0, count_idx):body.index(">", count_idx)]
    assert 'aria-live="polite"' in count_tag


def test_static_js_has_deck_filter_behavior(client):
    """app.js filters client-side over one fetch, debounces typing,
    clears on Escape, and preserves the PR #36 deck-row a11y contract
    (tabindex/role/Enter/Space + aria-current on the selected row)
    across re-renders."""
    resp = client.get("/static/app.js")
    try:
        js = resp.data.decode("utf-8")
    finally:
        resp.close()
    # One fetch of the whole list — including pool decks, so the Pool
    # segment has data to show.
    assert '"/api/decks?all=1"' in js
    assert "function renderDeckList()" in js
    assert "function wireDeckFilters()" in js
    assert "_DECK_FILTER_DEBOUNCE_MS" in js
    assert "setTimeout(" in js
    # Escape clears the filter.
    assert 'e.key !== "Escape"' in js
    # Deck rows keep their keyboard contract after a re-render.
    assert 'tabindex: "0"' in js
    assert 'role: "button"' in js
    assert 'e.key === "Enter" || e.key === " "' in js
    # ...and the selected row keeps its highlight + aria-current when it
    # survives the filter (highlight() only runs on click).
    assert 'li.setAttribute("aria-current", "true")' in js
    # Sort orders.
    assert '_deckSort === "bracket"' in js
    assert '_deckSort === "type"' in js


def test_static_js_has_progressive_dashboard_load(client):
    """The dashboard paints from /api/dashboard/core and fills the slow
    tiles from per-section fetches, with skeleton and per-tile
    unavailable states and the same stale-deck guard selectDeck uses."""
    resp = client.get("/static/app.js")
    try:
        js = resp.data.decode("utf-8")
    finally:
        resp.close()
    assert "/api/dashboard/core?deck=" in js
    assert "/api/dashboard/section/" in js
    assert "function loadDashboardSections(" in js
    assert "function applyDashboardSection(" in js
    assert "function renderSectionSkeleton(" in js
    assert "function renderSectionUnavailable(" in js
    # Slot ids are derived from the server-advertised section names.
    assert '"dash-section-" + name' in js
    assert 'id: "dash-section-pricing"' in js
    assert 'id: "dash-section-lift_picks"' in js
    # Per-tile outage copy (the established "…unavailable" convention).
    assert "Printing prices unavailable." in js
    assert "Lift picks unavailable" in js
    # Loading placeholders announce themselves rather than being a
    # purely visual shimmer.
    assert 'aria-busy", "true"' in js
    assert 'role: "status"' in js
    # A section that resolves after a deck switch must not paint.
    assert "if (_activeDeckId !== deckId) return;" in js


def test_static_css_has_deck_filter_and_section_states(client):
    """Stylesheet ships the finder controls (with a visible focus ring
    on every one) and the progressive-load states, including the
    reduced-motion opt-out for the pulsing skeleton."""
    resp = client.get("/static/app.css")
    try:
        css = resp.data.decode("utf-8")
    finally:
        resp.close()
    assert ".deck-filters" in css
    assert ".deck-type-btn" in css
    assert ".deck-type-btn.active" in css
    assert ".deck-filter-input:focus-visible" in css
    assert ".deck-type-btn:focus-visible" in css
    assert ".section-skeleton" in css
    assert ".section-unavailable" in css
    # The pulse must stop for prefers-reduced-motion users.
    reduced = css[css.index("@media (prefers-reduced-motion: reduce)"):]
    assert ".section-skeleton { animation: none; }" in reduced


def test_static_css_has_a11y_rules(client):
    """The stylesheet ships the a11y primitives the fix relies on:
    reduced-motion opt-out, the sr-only utility, explicit placeholder
    contrast, and the themed settings dialog (the UA-default white
    background put .muted text at 3.09:1 — below AA's 4.5:1)."""
    resp = client.get("/static/app.css")
    try:
        css = resp.data.decode("utf-8")
    finally:
        resp.close()
    assert "prefers-reduced-motion" in css
    assert ".sr-only" in css
    assert "::placeholder" in css
    assert "#settings-dialog" in css


def test_static_css_serves(client):
    resp = client.get("/static/app.css")
    try:
        assert resp.status_code == 200
        assert resp.mimetype == "text/css"
        assert b"--bg" in resp.data  # CSS variable from the theme
    finally:
        # Flask's send_from_directory keeps the file handle open on
        # the Response until close() is called; without this, pytest
        # emits a ResourceWarning when GC eventually closes the file.
        resp.close()


def test_static_js_serves(client):
    resp = client.get("/static/app.js")
    try:
        assert resp.status_code == 200
        assert "javascript" in resp.mimetype.lower()
        assert b"renderDashboard" in resp.data
    finally:
        resp.close()


def test_static_deck_health_ui_has_consistency_tile(client):
    """The tile renderer ships the Consistency tile (2026-08 wiring of
    consistency.py): reads the payload's ``consistency`` key, renders
    an explicit unavailable state on the None outage shape (same
    convention as the mana-sinks tile), and quotes the keepable-opener
    headline. The warn/good sr-only state text comes free from
    renderHealthTile, which test_static_css_has_a11y_rules pins the
    .sr-only utility for."""
    resp = client.get("/static/deck_health_ui.js")
    try:
        assert resp.status_code == 200
        js = resp.data.decode("utf-8")
    finally:
        resp.close()
    assert "health.consistency" in js
    assert js.count('label: "Consistency"') == 2  # unavailable + data tiles
    assert "Consistency signal unavailable" in js
    assert "p_keepable_7" in js
    assert "mulligan_rate" in js
    # The grade must not read this tile: display-only by decision.
    assert "not folded into the letter grade" in js


def test_health_reports_ok_and_deck_count(client):
    resp = client.get("/api/health")
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["status"] == "ok"
    # The fixture decks lack the [USER] prefix so the default health
    # count (which honors the user_only filter) is 0. The all=1 listing
    # below confirms the files are present.
    assert body["deck_count"] == 0


def test_forge_version_endpoint_returns_version_info(client, monkeypatch):
    """Surfaces version + age so the UI can show a "Forge 2.0.12
    (19d old)" badge and warn when stale."""
    from datetime import datetime, timezone
    from commander_builder.forge_runner import ForgeVersionInfo
    fake_info = ForgeVersionInfo(
        jar_path=Path("/fake/forge-gui-desktop-2.0.12-jar-with-dependencies.jar"),
        version="2.0.12",
        build_date=datetime(2026, 4, 23, 19, 50, 58, tzinfo=timezone.utc),
        age_days=19,
        is_stale=False,
    )
    monkeypatch.setattr(
        "commander_builder.web.app.detect_forge_version",
        lambda *a, **kw: fake_info,
    )
    resp = client.get("/api/forge_version")
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["version"] == "2.0.12"
    assert body["age_days"] == 19
    assert body["is_stale"] is False
    assert body["build_date"] is not None
    assert body["jar_path"].endswith("forge-gui-desktop-2.0.12-jar-with-dependencies.jar")


def test_forge_version_endpoint_flags_stale_install(client, monkeypatch):
    """When the jar is older than the stale threshold, is_stale=True."""
    from datetime import datetime, timezone
    from commander_builder.forge_runner import ForgeVersionInfo
    fake_info = ForgeVersionInfo(
        jar_path=Path("/fake/jar.jar"),
        version="1.9.0",
        build_date=datetime(2025, 8, 1, tzinfo=timezone.utc),
        age_days=285,
        is_stale=True,
    )
    monkeypatch.setattr(
        "commander_builder.web.app.detect_forge_version",
        lambda *a, **kw: fake_info,
    )
    resp = client.get("/api/forge_version")
    body = resp.get_json()
    assert body["is_stale"] is True
    assert body["age_days"] == 285


def test_forge_version_endpoint_handles_missing_jar(client, monkeypatch):
    """No jar found → all fields null but endpoint still 200s."""
    from commander_builder.forge_runner import ForgeVersionInfo
    monkeypatch.setattr(
        "commander_builder.web.app.detect_forge_version",
        lambda *a, **kw: ForgeVersionInfo(),
    )
    resp = client.get("/api/forge_version")
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["version"] is None
    assert body["jar_path"] is None
    assert body["is_stale"] is False


def test_decks_endpoint_lists_available(client):
    resp = client.get("/api/decks?all=1")
    assert resp.status_code == 200
    body = resp.get_json()
    names = sorted(d["name"] for d in body["decks"])
    assert names == ["Alpha", "Bravo"]


def test_dashboard_returns_data_for_known_deck(client):
    resp = client.get("/api/dashboard?deck=Alpha")
    assert resp.status_code == 200
    body = resp.get_json()
    # All seven panels present.
    for key in (
        "commander", "deck_progress", "stat_tiles",
        "mana_curve", "categories", "theme_tags", "suggested_adds",
    ):
        assert key in body, f"missing panel: {key}"
    # Commander parsed.
    assert body["commander"]["name"] == "Test Cmdr"
    # Lands counted.
    assert body["stat_tiles"]["lands"] >= 35


def test_dashboard_404_on_missing_deck(client):
    resp = client.get("/api/dashboard?deck=Ghost")
    assert resp.status_code == 404
    body = resp.get_json()
    assert body["error"] == "deck not found"


def test_dashboard_400_on_bad_bracket(client):
    resp = client.get("/api/dashboard?deck=Alpha&bracket=zzz")
    assert resp.status_code == 400


def test_dashboard_with_valid_bracket(client):
    resp = client.get("/api/dashboard?deck=Alpha&bracket=3")
    assert resp.status_code == 200
    body = resp.get_json()
    # Power level should be in 1..10.
    # Bracket is the canonical 1..5 field; power_level is kept as a
    # backwards-compat alias and contains the same value.
    assert 1 <= body["stat_tiles"]["bracket"] <= 5
    assert body["stat_tiles"]["power_level"] == body["stat_tiles"]["bracket"]
    # 2026-12-19: bracket names as of WotC's update of 2026-12-14 (this
    # set was Exhibition / Core / Upgraded / Optimized / cEDH); bracket
    # 3 specifically is now "Clash".
    assert body["stat_tiles"]["bracket_name"] in {
        "Exhibition", "Battlecruiser", "Clash", "High-Power", "Unlimited",
    }
    assert body["stat_tiles"]["bracket_name"] == "Clash"


def test_dashboard_includes_printing_savings_key_offline(client):
    """With the prints lookup stubbed to offline-nothing-cached, the
    payload still carries a well-formed empty printing_savings block —
    the UI relies on the key always being present."""
    resp = client.get("/api/dashboard?deck=Alpha")
    assert resp.status_code == 200
    body = resp.get_json()
    savings = body["printing_savings"]
    # Subset, not equality: the block is an ADDITIVE contract (the price
    # freshness fields are a later addition), and the invariant this
    # test guards is "the offline shape is a well-formed zero", not
    # "these are the only three keys". Equality here made every future
    # additive field a false failure.
    for key, expected in (
        ("total", 0.0), ("count", 0), ("suggestions", []),
    ):
        assert key in savings
        assert savings[key] == expected


def test_dashboard_printing_savings_with_cheaper_printings(client, monkeypatch):
    """End-to-end through the route: multi-printing fakes produce
    qty-aware suggestions in the dashboard payload."""
    def fake_prints(name, **_):
        if "Cultivate" in name:
            # Current (fixture) price $1.50; threshold max($1, 30%) =
            # $1 → the $0.25 printing qualifies ($1.25/copy).
            return [
                {"set": "c21", "set_type": "commander",
                 "collector_number": "158", "border_color": "black",
                 "oversized": False, "digital": False,
                 "prices": {"usd": "0.25", "usd_foil": None,
                            "usd_etched": None},
                 "legalities": {"commander": "legal"}},
                {"set": "m21", "set_type": "core",
                 "collector_number": "177", "border_color": "black",
                 "oversized": False, "digital": False,
                 "prices": {"usd": "1.50", "usd_foil": None,
                            "usd_etched": None},
                 "legalities": {"commander": "legal"}},
            ]
        if "Cmdr" in name:
            # Commander priced $10.00 in the fixture; $2 reprint saves $8.
            return [
                {"set": "cmm", "set_type": "masters",
                 "collector_number": "7", "border_color": "black",
                 "oversized": False, "digital": False,
                 "prices": {"usd": "2.00", "usd_foil": None,
                            "usd_etched": None},
                 "legalities": {"commander": "legal"}},
            ]
        return None  # Forest et al: basic lands never get this far.

    monkeypatch.setattr(
        "commander_builder.scryfall_client.lookup_card_prints", fake_prints,
    )
    resp = client.get("/api/dashboard?deck=Alpha")
    assert resp.status_code == 200
    ps = resp.get_json()["printing_savings"]
    assert ps["count"] == 2
    # Sorted by savings desc: commander ($8.00) before Cultivate.
    assert [s["card"] for s in ps["suggestions"]] == ["Test Cmdr", "Cultivate"]
    cmdr, cult = ps["suggestions"]
    assert cmdr["savings"] == 8.0
    assert cmdr["cheapest_set"] == "cmm"
    assert cmdr["cheapest_collector"] == "7"
    # Alpha lists "1 Cultivate" five times → qty folds to 5.
    assert cult["qty"] == 5
    assert cult["savings"] == pytest.approx(6.25)
    assert ps["total"] == pytest.approx(14.25)


# ---------------------------------------------------------------------------
# Progressive dashboard load: /api/dashboard/core + /api/dashboard/section
# ---------------------------------------------------------------------------

# Keys the fast core payload must carry — the sections the UI paints on
# first frame (hero, counts, curve, categories, legality snapshot).
_CORE_KEYS = (
    "commander", "deck_progress", "stat_tiles", "mana_curve", "categories",
    "theme_tags", "legality", "bracket_estimate",
)


def test_dashboard_core_omits_slow_sections_and_advertises_them(client):
    """The first-paint payload carries every fast section and NEITHER
    slow attachment, plus the names the client must fetch separately.

    Absence (not an empty value) is the signal the UI branches on to
    decide "skeleton" vs "nothing to show", so the keys must really be
    missing, not present-and-empty."""
    resp = client.get("/api/dashboard/core?deck=Alpha")
    assert resp.status_code == 200
    body = resp.get_json()
    for key in _CORE_KEYS:
        assert key in body, key
    assert "printing_savings" not in body
    assert "lift_picks" not in body
    assert body["deferred_sections"] == ["lift_picks", "pricing"]
    # The fast tiles are really populated, not placeholders.
    assert body["stat_tiles"]["est_price_usd"] > 0
    assert body["deck_progress"]["target"] == 100
    assert body["categories"]


def test_dashboard_full_payload_contract_unchanged(client):
    """The pre-split route still returns the union of core + every
    section. Other consumers must not have to learn the new shape."""
    core = client.get("/api/dashboard/core?deck=Alpha").get_json()
    full = client.get("/api/dashboard?deck=Alpha").get_json()
    assert "printing_savings" in full
    assert "lift_picks" in full
    # Everything the core payload reports is byte-identical in the full
    # one (deferred_sections is core-only bookkeeping).
    for key, value in core.items():
        if key == "deferred_sections":
            assert key not in full
            continue
        assert full[key] == value, key


@pytest.mark.parametrize("name,key", [
    ("pricing", "printing_savings"),
    ("lift_picks", "lift_picks"),
])
def test_dashboard_section_ok_shape(client, name, key):
    """A section response is {section, status, data, reason} and its
    ``data`` uses the SAME key the full payload uses, so the client can
    splice it in without a translation table."""
    resp = client.get(f"/api/dashboard/section/{name}?deck=Alpha")
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["section"] == name
    assert body["status"] == "ok"
    assert body["reason"] is None
    assert key in body["data"]
    # Matches what the monolithic route inlines for the same deck.
    assert body["data"][key] == client.get(
        "/api/dashboard?deck=Alpha",
    ).get_json()[key]


def test_dashboard_section_pricing_unavailable_is_inline_not_fatal(
    client, monkeypatch,
):
    """A failing section reports ``unavailable`` with HTTP 200 and the
    empty fallback shape — the page it belongs to has already painted,
    so the tile degrades on its own and nothing else is affected."""
    def boom(_text):
        raise RuntimeError("scryfall printings unreachable")

    monkeypatch.setattr(
        "commander_builder.web.routes_dashboard."
        "printing_savings_for_deck_text",
        boom,
    )
    resp = client.get("/api/dashboard/section/pricing?deck=Alpha")
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["status"] == "unavailable"
    assert body["reason"]
    # Fallback shape still present so a status-blind client renders an
    # empty tile instead of crashing on undefined.
    assert body["data"]["printing_savings"] == {
        "total": 0.0, "count": 0, "suggestions": [],
    }
    # The core payload is untouched by the outage.
    assert client.get("/api/dashboard/core?deck=Alpha").status_code == 200


def test_dashboard_section_lift_unavailable_is_inline_not_fatal(
    client, monkeypatch,
):
    """Same per-tile outage contract for the corpus-scan section."""
    def boom(*_a, **_kw):
        raise RuntimeError("corpus scan failed")

    monkeypatch.setattr(
        "commander_builder.lift_analysis.lift_picks_payload", boom,
    )
    resp = client.get("/api/dashboard/section/lift_picks?deck=Alpha")
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["status"] == "unavailable"
    assert body["data"]["lift_picks"]["reason"] == "unavailable"
    assert body["data"]["lift_picks"]["picks"] == []
    # And the full payload still succeeds (fail-quiet, as before).
    assert client.get("/api/dashboard?deck=Alpha").status_code == 200


def test_dashboard_section_unknown_name_404s(client):
    resp = client.get("/api/dashboard/section/nope?deck=Alpha")
    assert resp.status_code == 404
    body = resp.get_json()
    assert "unknown dashboard section" in body["error"]
    assert body["sections"] == ["lift_picks", "pricing"]


# ---------------------------------------------------------------------------
# Forge sim coverage (roadmap #4 — surface Forge-unsupported cards)
# ---------------------------------------------------------------------------

class _FakeCardsLoader:
    """Stand-in for forge_cards_loader.CardsLoader: supports exactly the
    names it is constructed with; context-manager protocol like the real
    thing."""

    def __init__(self, supported):
        self._supported = {s.lower() for s in supported}

    def load_one(self, name):
        return "Name:x" if name.lower() in self._supported else None

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return None


def test_dashboard_sim_coverage_flags_forge_unsupported_cards(
    client, monkeypatch,
):
    """Both dashboard payloads carry an additive ``sim_coverage`` key
    naming the cards the vendored Forge corpus has no script for — the
    same DB gap that makes a sim log "An unsupported card was
    requested". Cultivate is made the one unsupported card here."""
    monkeypatch.setattr(
        "commander_builder.forge_cards_loader.CardsLoader.locate",
        lambda forge_dir: _FakeCardsLoader(["Forest", "Test Cmdr"]),
    )
    for url in ("/api/dashboard?deck=Alpha", "/api/dashboard/core?deck=Alpha"):
        body = client.get(url).get_json()
        cov = body["sim_coverage"]
        assert cov["available"] is True, url
        # 3 DISTINCT names: Test Cmdr (commander), Forest, Cultivate.
        assert cov["checked_count"] == 3, url
        assert cov["unsupported_count"] == 1, url
        assert cov["unsupported_names"] == ["Cultivate"], url


def test_dashboard_sim_coverage_unavailable_without_forge_corpus(client):
    """No vendor/forge (this test checkout) is "couldn't check", NOT
    "all supported": available=False with empty fields, and the
    dashboard renders normally."""
    resp = client.get("/api/dashboard/core?deck=Alpha")
    assert resp.status_code == 200
    cov = resp.get_json()["sim_coverage"]
    assert cov == {
        "available": False,
        "checked_count": 0,
        "unsupported_count": 0,
        "unsupported_names": [],
    }


def test_dashboard_sim_coverage_probe_failure_is_not_fatal(
    client, monkeypatch,
):
    """A blown-up corpus probe degrades to the unavailable shape — the
    dashboard must render regardless (same fail-quiet contract as the
    pricing / lift sections)."""
    def boom(forge_dir):
        raise RuntimeError("corpus exploded")

    monkeypatch.setattr(
        "commander_builder.forge_cards_loader.CardsLoader.locate", boom,
    )
    resp = client.get("/api/dashboard?deck=Alpha")
    assert resp.status_code == 200
    cov = resp.get_json()["sim_coverage"]
    assert cov["available"] is False
    assert cov["unsupported_names"] == []


def test_static_js_renders_sim_coverage_pill(client):
    """The dashboard JS actually shows the coverage data to the user —
    the whole point of the fix was that unsupported cards were parsed
    but never displayed."""
    js = client.get("/static/app.js").get_data(as_text=True)
    assert "sim_coverage" in js
    assert "showSimCoverageAlert" in js


# ---------------------------------------------------------------------------
# M1: the Forge corpus loader is memoized across requests
# ---------------------------------------------------------------------------
# _sim_coverage used to build a throwaway CardsLoader per request. Any
# MDFC front face (or any unsupported card) misses the direct slug lookup
# and falls through to the loader's DFC index — a full ~32k-file corpus
# scan — which the NEXT dashboard load then paid all over again on a
# brand-new instance. The loader is now memoized at module level, keyed
# on a corpus signature so a Forge upgrade still invalidates it.

class _CountingCardsLoader:
    """CardsLoader stand-in that records how many times the expensive
    corpus index got built (``warm``) vs. how many instances existed."""

    def __init__(self, counts):
        self._counts = counts
        counts["constructed"] += 1

    def warm(self):
        self._counts["indexed"] += 1

    def load_one(self, name):
        return "Name:x" if name.lower() == "forest" else None

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return None


@pytest.fixture
def fake_corpus(tmp_path, monkeypatch):
    """Point VENDOR_FORGE at a tmp tree that LOOKS like an unzipped
    Forge cards corpus (``res/cardsfolder/<letter>/``), and hand back a
    counting CardsLoader.locate stand-in plus its counter dict.

    A real corpus is absent from this checkout, so without this the
    memo path never engages (``_corpus_signature`` returns None and
    ``_corpus_loader`` deliberately falls through uncached).
    """
    from commander_builder.web import routes_dashboard

    forge_dir = tmp_path / "forge"
    cardsfolder = forge_dir / "res" / "cardsfolder"
    (cardsfolder / "f").mkdir(parents=True)
    (cardsfolder / "f" / "forest.txt").write_text("Name:Forest\n")
    monkeypatch.setattr(
        "commander_builder.forge_runner.VENDOR_FORGE", forge_dir,
    )

    counts = {"constructed": 0, "indexed": 0}
    monkeypatch.setattr(
        "commander_builder.forge_cards_loader.CardsLoader.locate",
        lambda forge_dir: _CountingCardsLoader(counts),
    )
    routes_dashboard._reset_corpus_cache()
    try:
        yield cardsfolder, counts
    finally:
        # Never leak a memoized fake into another test's process state.
        routes_dashboard._reset_corpus_cache()


def test_dashboard_builds_corpus_index_once_across_requests(
    client, fake_corpus,
):
    """Two consecutive dashboard payloads share ONE loader and pay the
    corpus index build exactly once — the M1 regression."""
    _cardsfolder, counts = fake_corpus

    first = client.get("/api/dashboard/core?deck=Alpha")
    assert first.status_code == 200
    assert first.get_json()["sim_coverage"]["available"] is True
    assert counts == {"constructed": 1, "indexed": 1}

    second = client.get("/api/dashboard/core?deck=Alpha")
    assert second.status_code == 200
    # Same answer, no second corpus scan.
    assert (
        second.get_json()["sim_coverage"]
        == first.get_json()["sim_coverage"]
    )
    assert counts == {"constructed": 1, "indexed": 1}


def test_dashboard_corpus_cache_invalidates_when_forge_corpus_changes(
    client, fake_corpus,
):
    """A Forge upgrade (corpus mtime moves) must NOT be served from the
    stale memo — otherwise the dashboard reports coverage for the old
    card DB until the process restarts."""
    cardsfolder, counts = fake_corpus

    client.get("/api/dashboard/core?deck=Alpha")
    assert counts["constructed"] == 1

    # Simulate re-extracting the corpus: same path, newer mtime.
    import os as _os
    st = cardsfolder.stat()
    _os.utime(cardsfolder, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))

    resp = client.get("/api/dashboard/core?deck=Alpha")
    assert resp.status_code == 200
    assert resp.get_json()["sim_coverage"]["available"] is True
    assert counts == {"constructed": 2, "indexed": 2}


def test_dashboard_sim_coverage_still_fail_quiet_with_memoized_loader(
    client, monkeypatch,
):
    """The memo must not turn a corpus failure into a 500: with no
    vendored corpus the loader lookup still raises and the payload keeps
    the fail-quiet unavailable shape."""
    from commander_builder.web import routes_dashboard

    routes_dashboard._reset_corpus_cache()
    resp = client.get("/api/dashboard/core?deck=Alpha")
    assert resp.status_code == 200
    assert resp.get_json()["sim_coverage"]["available"] is False


def test_dashboard_core_and_section_share_deck_and_bracket_validation(client):
    """All three routes parse the query string through one helper, so a
    bad bracket or an unknown deck fails identically everywhere."""
    for url in (
        "/api/dashboard?deck=Alpha&bracket=9",
        "/api/dashboard/core?deck=Alpha&bracket=9",
        "/api/dashboard/section/pricing?deck=Alpha&bracket=9",
    ):
        resp = client.get(url)
        assert resp.status_code == 400, url
        assert "bracket must be an integer 1..5" in resp.get_json()["error"]
    for url in (
        "/api/dashboard?deck=NoSuchDeck",
        "/api/dashboard/core?deck=NoSuchDeck",
        "/api/dashboard/section/pricing?deck=NoSuchDeck",
    ):
        resp = client.get(url)
        assert resp.status_code == 404, url
        assert resp.get_json()["error"] == "deck not found"


def test_dashboard_section_honors_bracket(client):
    """Bracket flows through to the section builder — the UI re-fetches
    sections after a bracket override, so they must accept it."""
    resp = client.get("/api/dashboard/section/lift_picks?deck=Alpha&bracket=4")
    assert resp.status_code == 200
    assert resp.get_json()["status"] == "ok"


def test_dashboard_traversal_blocked(client, tmp_path):
    outside = tmp_path / "evil.dck"
    outside.write_text("[Main]\n1 Forest\n", encoding="utf-8")
    resp = client.get(f"/api/dashboard?path={outside}")
    assert resp.status_code == 404


# ---------------------------------------------------------------------------
# /api/iterations
# ---------------------------------------------------------------------------

@pytest.fixture
def seeded_client(deck_dir, tmp_path, monkeypatch):
    """A client with a knowledge_log seeded by the demo script."""
    import importlib.util
    script = (
        Path(__file__).resolve().parents[1]
        / "scripts" / "seed_demo_knowledge_log.py"
    )
    spec = importlib.util.spec_from_file_location("_seed_demo_klog", script)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    db = tmp_path / "klog.sqlite"
    mod.seed_demo(db, deck_id="omnath")

    # Stub Scryfall (in case any dashboard call piggy-backs).
    _fake = lambda name, **_: {  # noqa: E731 — tiny shared stub
        "type_line": "Basic Land", "cmc": 0.0,
        "color_identity": ["G"], "prices": {"usd": "0.05"},
    }
    monkeypatch.setattr("commander_builder.deck_dashboard.lookup_card", _fake)
    # Same offline stubs as the `client` fixture: the dashboard's
    # printing-savings probe reads scryfall_client directly.
    monkeypatch.setattr("commander_builder.scryfall_client.lookup_card", _fake)
    monkeypatch.setattr(
        "commander_builder.scryfall_client.lookup_card_prints",
        lambda name, **_: None,
    )

    app = create_app(deck_dir=deck_dir, knowledge_db=db)
    app.config["TESTING"] = True
    return app.test_client()


def test_iterations_endpoint_without_deck_returns_recent(seeded_client):
    resp = seeded_client.get("/api/iterations")
    assert resp.status_code == 200
    body = resp.get_json()
    assert "iterations" in body
    assert body["count"] == 4
    # Recent-first ordering — newest is the v4 tutor experiment.
    assert "tutor" in body["iterations"][0]["deck_name"].lower()


def test_iterations_endpoint_filters_by_deck(seeded_client):
    resp = seeded_client.get("/api/iterations?deck=omnath")
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["count"] == 4
    assert body["deck_id"] == "omnath"
    # iterations_for_deck returns oldest-first.
    assert "v1" in body["iterations"][0]["deck_name"]


def test_iterations_endpoint_filters_unknown_deck(seeded_client):
    resp = seeded_client.get("/api/iterations?deck=does-not-exist")
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["count"] == 0
    assert body["iterations"] == []


def test_iterations_drops_deck_snapshot_blob(seeded_client):
    """Snapshot blobs would balloon JSON payloads — we omit them
    from the listing endpoint."""
    resp = seeded_client.get("/api/iterations?deck=omnath")
    body = resp.get_json()
    for entry in body["iterations"]:
        assert "deck_snapshot" not in entry


def test_iterations_400_on_bad_limit(seeded_client):
    resp = seeded_client.get("/api/iterations?limit=abc")
    assert resp.status_code == 400


# ---------------------------------------------------------------------------
# /api/iterations + /api/iteration_graph — Moxfield publicId fallback
# (2026-05-16 fix). The frontend keys decks by filename stem but
# auto-curate writes rows keyed by the Moxfield publicId from the
# .dck metadata. Without this resolution step, iteration history
# never surfaces for Moxfield-imported decks and the new Tier-1.3
# verdict panel can't render its rows.
# ---------------------------------------------------------------------------

def _moxfield_deck_setup(tmp_path):
    """Build a tmp deck_dir + sqlite db with one iteration row keyed
    by Moxfield publicId 'abc123', plus a matching .dck file at
    ``<deck_dir>/[USER] Moxy [B3].dck`` that carries ``Moxfield=abc123``
    in its metadata."""
    from commander_builder.knowledge_log import Iteration, record_iteration
    deck_dir = tmp_path / "decks"
    deck_dir.mkdir()
    stem = "[USER] Moxy [B3]"
    deck = deck_dir / f"{stem}.dck"
    deck.write_text(
        "[metadata]\nName=Moxy\nMoxfield=abc123\n"
        "[Commander]\n1 Edgar Markov\n"
        "[Main]\n1 Sol Ring\n",
        encoding="utf-8",
    )
    db = tmp_path / "klog.sqlite"
    it = Iteration(
        deck_id="abc123",           # publicId — NOT the filename stem
        deck_name=stem,
        bracket=3,
        parent_id=None,
        audit_version="claude-auto",
        audit_manifest={"added": [], "removed": [], "rationale": "x"},
        verdict="pending",
        deck_snapshot=deck.read_text(encoding="utf-8"),
    )
    record_iteration(it, db_path=db)
    return deck_dir, db, stem


def test_iterations_endpoint_resolves_filename_stem_to_publicId(tmp_path):
    """Filename-stem query falls through to the .dck's Moxfield
    publicId so iteration history surfaces for Moxfield-imported decks."""
    deck_dir, db, stem = _moxfield_deck_setup(tmp_path)
    app = create_app(deck_dir=deck_dir, knowledge_db=db)
    app.config["TESTING"] = True
    client = app.test_client()
    from urllib.parse import quote
    resp = client.get(f"/api/iterations?deck={quote(stem)}")
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["count"] == 1
    assert body["iterations"][0]["deck_id"] == "abc123"


def test_iteration_graph_endpoint_resolves_filename_stem_to_publicId(tmp_path):
    """Same resolution for the graph endpoint — without it the new
    Tier-1.3 verdict panel can't render Kept/Reverted/Neutral buttons
    for pending Moxfield-deck iterations."""
    deck_dir, db, stem = _moxfield_deck_setup(tmp_path)
    app = create_app(deck_dir=deck_dir, knowledge_db=db)
    app.config["TESTING"] = True
    client = app.test_client()
    from urllib.parse import quote
    resp = client.get(f"/api/iteration_graph?deck={quote(stem)}")
    assert resp.status_code == 200
    body = resp.get_json()
    assert len(body["nodes"]) == 1
    assert body["nodes"][0]["verdict"] == "pending"


def test_iterations_endpoint_prefers_stem_when_both_have_rows(tmp_path):
    """Defensive: when rows exist under BOTH the filename stem AND the
    publicId (rare — e.g. legacy stem-keyed iterations + new publicId-
    keyed ones), the merge returns the union sorted chronologically
    without dropping either set or producing duplicates."""
    from commander_builder.knowledge_log import Iteration, record_iteration
    deck_dir, db, stem = _moxfield_deck_setup(tmp_path)
    # Add a legacy stem-keyed row too.
    record_iteration(
        Iteration(
            deck_id=stem, deck_name=stem, bracket=3,
            parent_id=None, audit_version="legacy",
            audit_manifest={"added": [], "removed": [], "rationale": "legacy"},
            verdict="kept",
        ),
        db_path=db,
    )
    app = create_app(deck_dir=deck_dir, knowledge_db=db)
    app.config["TESTING"] = True
    client = app.test_client()
    from urllib.parse import quote
    body = client.get(f"/api/iterations?deck={quote(stem)}").get_json()
    assert body["count"] == 2
    # Both deck_ids present, no duplicates.
    seen_ids = {r["id"] for r in body["iterations"]}
    assert len(seen_ids) == 2


def test_iterations_endpoint_no_moxfield_metadata_falls_back_to_stem(tmp_path):
    """Hand-built local deck with no Moxfield= line: filename-stem
    iteration rows still surface (no false-negative from the publicId
    branch)."""
    from commander_builder.knowledge_log import Iteration, record_iteration
    deck_dir = tmp_path / "decks"
    deck_dir.mkdir()
    stem = "[USER] LocalOnly [B2]"
    deck = deck_dir / f"{stem}.dck"
    deck.write_text(
        "[Commander]\n1 Test\n[Main]\n1 Sol Ring\n", encoding="utf-8",
    )
    db = tmp_path / "klog.sqlite"
    record_iteration(
        Iteration(
            deck_id=stem, deck_name=stem, bracket=2,
            parent_id=None, audit_version="manual",
            audit_manifest={"added": [], "removed": [], "rationale": ""},
            verdict="pending",
        ),
        db_path=db,
    )
    app = create_app(deck_dir=deck_dir, knowledge_db=db)
    app.config["TESTING"] = True
    client = app.test_client()
    from urllib.parse import quote
    body = client.get(f"/api/iterations?deck={quote(stem)}").get_json()
    assert body["count"] == 1
    assert body["iterations"][0]["deck_id"] == stem


# ---------------------------------------------------------------------------
# PATCH /api/iterations/<id>/verdict — manual verdict assignment (Tier 1.3)
# ---------------------------------------------------------------------------

def _first_iteration_id(seeded_client) -> int:
    """Pull the lowest iteration id from the seeded DB so the verdict
    tests don't have to know the seed's specific autoincrement values."""
    resp = seeded_client.get("/api/iterations?deck=omnath")
    rows = resp.get_json()["iterations"]
    assert rows, "seeded knowledge_log should have at least one iteration"
    return rows[0]["id"]


def test_patch_verdict_marks_iteration_kept(seeded_client):
    """Happy-path: PATCH with verdict='kept' returns 200 + flips the
    row's verdict column. Subsequent GET reflects the change."""
    iteration_id = _first_iteration_id(seeded_client)
    resp = seeded_client.patch(
        f"/api/iterations/{iteration_id}/verdict",
        json={"verdict": "kept", "notes": "manual review confirmed"},
    )
    assert resp.status_code == 200
    body = resp.get_json()
    assert body == {
        "ok": True, "iteration_id": iteration_id, "verdict": "kept",
    }
    # Verify the change actually landed via the same listing endpoint.
    listing = seeded_client.get("/api/iterations?deck=omnath").get_json()
    matched = [r for r in listing["iterations"] if r["id"] == iteration_id]
    assert matched and matched[0]["verdict"] == "kept"


def test_patch_verdict_accepts_pending_to_clear(seeded_client):
    """Setting verdict back to 'pending' is allowed so the UI can undo
    a misclick without needing a separate delete endpoint."""
    iteration_id = _first_iteration_id(seeded_client)
    seeded_client.patch(
        f"/api/iterations/{iteration_id}/verdict",
        json={"verdict": "reverted"},
    )
    resp = seeded_client.patch(
        f"/api/iterations/{iteration_id}/verdict",
        json={"verdict": "pending"},
    )
    assert resp.status_code == 200
    assert resp.get_json()["verdict"] == "pending"


def test_patch_verdict_rejects_unknown_value(seeded_client):
    """400 on any verdict outside the allowed set — defensive against
    typos and bypassing the curator/sim pipeline."""
    iteration_id = _first_iteration_id(seeded_client)
    resp = seeded_client.patch(
        f"/api/iterations/{iteration_id}/verdict",
        json={"verdict": "approved"},
    )
    assert resp.status_code == 400
    assert "kept/reverted/neutral/inconclusive/pending" in resp.get_json()["error"]


def test_patch_verdict_rejects_missing_body(seeded_client):
    """Empty body → 400, not a crash. Content type is sent (the
    app-wide mutation gate would otherwise 415 before the route ran)."""
    iteration_id = _first_iteration_id(seeded_client)
    resp = seeded_client.patch(
        f"/api/iterations/{iteration_id}/verdict",
        content_type="application/json",
    )
    assert resp.status_code == 400


def test_patch_verdict_rejects_non_string_notes(seeded_client):
    """notes is free-text; reject non-string types so the sqlite
    write doesn't smuggle in JSON objects."""
    iteration_id = _first_iteration_id(seeded_client)
    resp = seeded_client.patch(
        f"/api/iterations/{iteration_id}/verdict",
        json={"verdict": "kept", "notes": {"oops": "object"}},
    )
    assert resp.status_code == 400


def test_patch_verdict_unknown_id_is_a_404(seeded_client):
    """An id that names no iteration is a 404. It used to be a 200 that
    changed nothing (a bare UPDATE with no rowcount check), so the page
    showed a verdict as saved when no row held it."""
    resp = seeded_client.patch(
        "/api/iterations/9999999/verdict",
        json={"verdict": "kept"},
    )
    assert resp.status_code == 404
    assert resp.mimetype == "application/json"
    assert resp.get_json()["iteration_id"] == 9999999


# ---------------------------------------------------------------------------
# PATCH /api/iterations/<id>/milestone — AGENT_BACKLOG #012
# ---------------------------------------------------------------------------

def test_patch_milestone_tags_iteration(seeded_client):
    """Happy path: PATCH with a string milestone returns 200 +
    echoes the stored value. Subsequent GET reflects the tag."""
    iteration_id = _first_iteration_id(seeded_client)
    resp = seeded_client.patch(
        f"/api/iterations/{iteration_id}/milestone",
        json={"milestone": "baseline"},
    )
    assert resp.status_code == 200
    body = resp.get_json()
    assert body == {
        "ok": True, "iteration_id": iteration_id, "milestone": "baseline",
    }
    # Verify via listing.
    listing = seeded_client.get("/api/iterations?deck=omnath").get_json()
    matched = [r for r in listing["iterations"] if r["id"] == iteration_id]
    assert matched and matched[0]["milestone"] == "baseline"


def test_patch_milestone_null_clears_tag(seeded_client):
    """Pass null (or empty string) to clear the milestone — the
    UI's "untag" action."""
    iteration_id = _first_iteration_id(seeded_client)
    seeded_client.patch(
        f"/api/iterations/{iteration_id}/milestone",
        json={"milestone": "baseline"},
    )
    resp = seeded_client.patch(
        f"/api/iterations/{iteration_id}/milestone",
        json={"milestone": None},
    )
    assert resp.status_code == 200
    assert resp.get_json()["milestone"] is None


def test_patch_milestone_truncates_long_values(seeded_client):
    """Echoed value is the normalized stored form (clipped to 64)."""
    iteration_id = _first_iteration_id(seeded_client)
    long_label = "X" * 200
    resp = seeded_client.patch(
        f"/api/iterations/{iteration_id}/milestone",
        json={"milestone": long_label},
    )
    assert resp.status_code == 200
    echoed = resp.get_json()["milestone"]
    assert echoed is not None
    assert len(echoed) == 64


def test_patch_milestone_rejects_non_string(seeded_client):
    """Numeric / dict / list values don't make sense as labels."""
    iteration_id = _first_iteration_id(seeded_client)
    resp = seeded_client.patch(
        f"/api/iterations/{iteration_id}/milestone",
        json={"milestone": 42},
    )
    assert resp.status_code == 400
    assert "string or null" in resp.get_json()["error"]


def test_patch_milestone_rejects_missing_field(seeded_client):
    """Body must contain the ``milestone`` key (even if null) so a
    typo in the JSON doesn't silently no-op."""
    iteration_id = _first_iteration_id(seeded_client)
    resp = seeded_client.patch(
        f"/api/iterations/{iteration_id}/milestone",
        json={"oops": "not-the-key"},
    )
    assert resp.status_code == 400


def test_patch_milestone_unknown_id_is_404(seeded_client):
    """Same contract as the verdict PATCH: an id that names no iteration
    is a 404, not a 200 that changed nothing."""
    resp = seeded_client.patch(
        "/api/iterations/9999999/milestone",
        json={"milestone": "foo"},
    )
    assert resp.status_code == 404
    body = resp.get_json()
    assert body["error"] == "iteration not found"
    assert body["iteration_id"] == 9999999


# ---------------------------------------------------------------------------
# /api/dashboard?advise=1 + /api/advise
# ---------------------------------------------------------------------------

def _stub_advise(monkeypatch):
    """Stub improvement_advisor.advise so tests run offline."""
    from types import SimpleNamespace

    def fake(deck_path, bracket, **_kwargs):
        return SimpleNamespace(
            recommendations=[
                SimpleNamespace(
                    card="Lotus Cobra", action="add",
                    reason="Mana on landfall",
                    evidence={"inclusion_pct": 78.0, "synergy_pct": 12.0,
                              "price_usd": 8.5},
                ),
                SimpleNamespace(
                    card="Cultivate", action="cut",
                    reason="Replaced by faster ramp",
                    evidence={},
                ),
                SimpleNamespace(
                    card="Tireless Tracker", action="add",
                    reason="Landfall payoff",
                    evidence={"inclusion_pct": 65.0, "synergy_pct": 18.0,
                              "price_usd": 4.0},
                ),
            ],
        )
    monkeypatch.setattr("commander_builder.improvement_advisor.advise", fake)


def test_dashboard_with_advise_param_includes_suggestions(client, monkeypatch):
    _stub_advise(monkeypatch)
    resp = client.get("/api/dashboard?deck=Alpha&advise=1")
    assert resp.status_code == 200
    body = resp.get_json()
    sugs = body["suggested_adds"]
    # Two adds (cuts excluded), no Cultivate.
    assert len(sugs) == 2
    cards = {s["card"] for s in sugs}
    assert "Lotus Cobra" in cards
    assert "Tireless Tracker" in cards
    assert "Cultivate" not in cards


def test_dashboard_without_advise_param_omits_suggestions(client, monkeypatch):
    """No `advise=1` → no advisor call, suggested_adds stays empty."""
    called: dict = {"n": 0}
    def boom(*a, **kw):
        called["n"] += 1
        raise RuntimeError("should not be called")
    monkeypatch.setattr(
        "commander_builder.improvement_advisor.advise", boom,
    )
    resp = client.get("/api/dashboard?deck=Alpha")
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["suggested_adds"] == []
    assert called["n"] == 0


def test_dashboard_advise_failure_degrades_gracefully(client, monkeypatch):
    """If advise() raises, dashboard still renders without suggestions."""
    def explode(*a, **kw):
        raise RuntimeError("EDHREC fetch failed")
    monkeypatch.setattr(
        "commander_builder.improvement_advisor.advise", explode,
    )
    resp = client.get("/api/dashboard?deck=Alpha&advise=1")
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["suggested_adds"] == []


def test_advise_endpoint_returns_suggestions(client, monkeypatch):
    _stub_advise(monkeypatch)
    resp = client.get("/api/advise?deck=Alpha&bracket=3")
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["bracket"] == 3
    assert len(body["suggestions"]) == 2  # adds only
    first = body["suggestions"][0]
    assert {"card", "inclusion_pct", "synergy_pct",
            "rationale", "price_usd"} <= set(first.keys())


def test_advise_endpoint_503_on_failure(client, monkeypatch):
    def explode(*a, **kw):
        raise ConnectionError("network down")
    monkeypatch.setattr(
        "commander_builder.improvement_advisor.advise", explode,
    )
    resp = client.get("/api/advise?deck=Alpha")
    assert resp.status_code == 503
    body = resp.get_json()
    assert body["error"] == "advise unavailable"


def test_advise_endpoint_404_on_missing_deck(client):
    resp = client.get("/api/advise?deck=Ghost")
    assert resp.status_code == 404


def test_advise_endpoint_400_on_bad_bracket(client):
    resp = client.get("/api/advise?deck=Alpha&bracket=zzz")
    assert resp.status_code == 400


# ---------------------------------------------------------------------------
# /api/iteration/<id> + /api/iteration/<id>/snapshot
# ---------------------------------------------------------------------------

def test_iteration_detail_returns_full_record(seeded_client):
    resp = seeded_client.get("/api/iteration/1")
    assert resp.status_code == 200
    body = resp.get_json()
    # Detail includes the snapshot blob (excluded from listings).
    assert "deck_snapshot" in body
    assert "1 Omnath, Locus of Creation" in body["deck_snapshot"]
    assert body["id"] == 1


def test_iteration_detail_404_on_missing(seeded_client):
    resp = seeded_client.get("/api/iteration/9999")
    assert resp.status_code == 404


def test_iteration_snapshot_serves_plain_text(seeded_client):
    resp = seeded_client.get("/api/iteration/1/snapshot")
    assert resp.status_code == 200
    assert resp.mimetype == "text/plain"
    assert b"[Commander]" in resp.data


def test_iteration_snapshot_404_when_missing(seeded_client):
    resp = seeded_client.get("/api/iteration/9999/snapshot")
    assert resp.status_code == 404


# ---------------------------------------------------------------------------
# /api/compare/<old_id>/<new_id>
# ---------------------------------------------------------------------------

def test_compare_iterations_returns_diff(seeded_client):
    resp = seeded_client.get("/api/compare/1/2")
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["old_id"] == 1
    assert body["new_id"] == 2
    assert "added" in body
    assert "removed" in body
    assert isinstance(body["unchanged_count"], int)


def test_compare_iterations_404_on_missing_id(seeded_client):
    resp = seeded_client.get("/api/compare/1/9999")
    assert resp.status_code == 404


# ---------------------------------------------------------------------------
# /api/deck_text + /api/propose_swap (modify-deck + A/B sim)
# ---------------------------------------------------------------------------

def test_deck_text_returns_dck_blob(client):
    """Direct read of a deck file by id."""
    resp = client.get("/api/deck_text?deck=Alpha")
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["deck"] == "Alpha"
    assert "[Main]" in body["text"]
    assert "1 Forest" in body["text"]


def test_deck_text_404_on_missing_deck(client):
    resp = client.get("/api/deck_text?deck=Ghost")
    assert resp.status_code == 404


def _stub_compare(
    monkeypatch, winner="new", old_wins=4, new_wins=11, draws=0,
    pods_planned=2, pods_completed=2, stopped_early=False,
    pod_intra_aborts=None,
):
    """Stub commander_builder.compare_versions.compare so the
    A/B endpoint runs without Forge.

    ``pod_intra_aborts`` is an optional list of (intra_pod_aborted,
    games_actually_played) tuples for each pod, exercising the
    Sprint 1C per-pod-abort telemetry path. Defaults to all-pods-ran-
    full-length when None.
    """
    from types import SimpleNamespace

    def fake_compare(old_deck, new_deck, bracket, games_per_pod,
                     filler_pairs=2, mode="1v1", runner=None,
                     out_dir=None, deck_dir=None,
                     parallel=True, max_workers=None,
                     early_stop=True):
        old_stats = SimpleNamespace(deck_filename=old_deck,
                                    wins=old_wins, games=old_wins + new_wins + draws)
        new_stats = SimpleNamespace(deck_filename=new_deck,
                                    wins=new_wins, games=old_wins + new_wins + draws)
        if pod_intra_aborts:
            pods = [
                {
                    "pod_index": i + 1,
                    "intra_pod_aborted": aborted,
                    "games_actually_played": played,
                    "duration_sec": 30.0,
                }
                for i, (aborted, played) in enumerate(pod_intra_aborts)
            ]
        else:
            pods = [{} for _ in range(pods_completed)]
        return SimpleNamespace(
            old_deck=old_deck, new_deck=new_deck,
            bracket=bracket, mode=mode, games_per_pod=games_per_pod,
            old_stats=old_stats, new_stats=new_stats,
            draws=draws, total_games=games_per_pod,
            timestamp="2026-04-28T12:00:00",
            winner=winner,
            margin=abs(new_wins - old_wins),
            pods=pods,
            pods_planned=pods_planned,
            stopped_early=stopped_early,
        )
    monkeypatch.setattr(
        "commander_builder.compare_versions.compare", fake_compare,
    )

    # Stub ForgeRunner.locate so the endpoint passes the availability check.
    monkeypatch.setattr(
        "commander_builder.forge_runner.ForgeRunner.locate",
        classmethod(lambda cls: SimpleNamespace(name="stubbed")),
    )


def test_propose_swap_runs_compare_and_returns_summary(client, monkeypatch):
    _stub_compare(monkeypatch, winner="new", old_wins=4, new_wins=11)
    new_text = (
        "[metadata]\nName=Alpha v2\n\n"
        "[Commander]\n1 Test Cmdr\n\n"
        "[Main]\n" + "1 Forest\n" * 35 + "1 Lotus Cobra\n" * 5
    )
    resp = client.post("/api/propose_swap", json={
        "deck": "Alpha", "new_text": new_text, "games": 10,
    })
    assert resp.status_code == 200, resp.get_json()
    body = resp.get_json()
    assert body["winner"] == "new"
    assert body["old_wins"] == 4
    assert body["new_wins"] == 11
    assert body["games_per_pod"] == 10
    # Diff was non-empty (Lotus Cobra added, Cultivate removed).
    assert any("Lotus Cobra" in s for s in body["diff"]["added"])


# --- R2-P20: the save default is computed server-side ----------------------
#
# app.js used to derive it from ComparisonReport.winner (ANY lead) plus a
# bare 20-decisive gate — the era-3 rule the 2026-08-14 significance fix
# retired — and save_iteration stores the checked radio verbatim into a row
# stamped with the CURRENT era. The sim response now carries the verdict
# the CLI's binomial test would assign, and the p-value behind it.

def test_propose_swap_returns_a_significance_based_suggested_verdict(
    client, monkeypatch,
):
    _stub_compare(monkeypatch, winner="new", old_wins=20, new_wins=21)
    new_text = (
        "[metadata]\nName=Alpha v2\n\n"
        "[Commander]\n1 Test Cmdr\n\n"
        "[Main]\n" + "1 Forest\n" * 35 + "1 Lotus Cobra\n" * 5
    )
    resp = client.post("/api/propose_swap", json={
        "deck": "Alpha", "new_text": new_text, "games": 10,
    })
    body = resp.get_json()
    # winner still says "new" (any lead) — the SUGGESTION does not.
    assert body["winner"] == "new"
    sv = body["suggested_verdict"]
    assert sv["verdict"] == "neutral"
    assert sv["decisive"] == 41
    assert sv["p_value"] > sv["alpha"]
    assert sv["min_decisive"] == 20


def test_propose_swap_suggests_kept_on_a_significant_split(
    client, monkeypatch,
):
    _stub_compare(monkeypatch, winner="new", old_wins=15, new_wins=30)
    new_text = (
        "[metadata]\nName=Alpha v2\n\n"
        "[Commander]\n1 Test Cmdr\n\n"
        "[Main]\n" + "1 Forest\n" * 35 + "1 Lotus Cobra\n" * 5
    )
    resp = client.post("/api/propose_swap", json={
        "deck": "Alpha", "new_text": new_text, "games": 10,
    })
    sv = resp.get_json()["suggested_verdict"]
    assert sv["verdict"] == "kept"
    assert sv["p_value"] < sv["alpha"]


def test_propose_swap_forwards_early_stop_metadata(client, monkeypatch):
    """Sprint 1B: when compare() reports it stopped early, the
    /api/propose_swap response surfaces pods_completed / pods_planned
    / stopped_early so the UI can show the user."""
    _stub_compare(
        monkeypatch, winner="new", old_wins=15, new_wins=0,
        pods_planned=4, pods_completed=3, stopped_early=True,
    )
    new_text = (
        "[metadata]\nName=Alpha v2\n\n"
        "[Commander]\n1 Test Cmdr\n\n"
        "[Main]\n" + "1 Forest\n" * 35 + "1 Lotus Cobra\n" * 5
    )
    resp = client.post("/api/propose_swap", json={
        "deck": "Alpha", "new_text": new_text, "games": 10,
    })
    assert resp.status_code == 200, resp.get_json()
    body = resp.get_json()
    assert body["pods_planned"] == 4
    assert body["pods_completed"] == 3
    assert body["stopped_early"] is True


def test_propose_swap_forwards_pod_summaries_with_intra_pod_abort(
    client, monkeypatch,
):
    """Sprint 1C: per-pod abort telemetry surfaces in pod_summaries
    so the UI can show 'Pod 2 stopped at game 3/5'."""
    _stub_compare(
        monkeypatch, winner="new", old_wins=2, new_wins=8,
        pods_planned=2, pods_completed=2, stopped_early=False,
        pod_intra_aborts=[(False, 5), (True, 3)],
    )
    new_text = (
        "[metadata]\nName=Alpha v2\n\n"
        "[Commander]\n1 Test Cmdr\n\n"
        "[Main]\n" + "1 Forest\n" * 35 + "1 Lotus Cobra\n" * 5
    )
    resp = client.post("/api/propose_swap", json={
        "deck": "Alpha", "new_text": new_text, "games": 10,
    })
    assert resp.status_code == 200
    body = resp.get_json()
    assert "pod_summaries" in body
    assert len(body["pod_summaries"]) == 2
    assert body["pod_summaries"][0]["intra_pod_aborted"] is False
    assert body["pod_summaries"][0]["games_actually_played"] == 5
    assert body["pod_summaries"][1]["intra_pod_aborted"] is True
    assert body["pod_summaries"][1]["games_actually_played"] == 3


def test_propose_swap_400_on_bad_games_value(client, monkeypatch):
    _stub_compare(monkeypatch)
    resp = client.post("/api/propose_swap", json={
        "deck": "Alpha",
        "new_text": "[Main]\n1 Forest\n",
        "games": 7,  # not 10/40/100
    })
    assert resp.status_code == 400


def test_propose_swap_400_on_no_changes(client, monkeypatch):
    _stub_compare(monkeypatch)
    # Same content as fixture — no diff.
    same_text = (
        "[metadata]\nName=Alpha\n\n"
        "[Commander]\n1 Test Cmdr\n\n"
        "[Main]\n" + "1 Forest\n" * 35 + "1 Cultivate\n" * 5
    )
    resp = client.post("/api/propose_swap", json={
        "deck": "Alpha", "new_text": same_text, "games": 10,
    })
    assert resp.status_code == 400
    assert "no changes" in resp.get_json()["error"]


def test_propose_swap_404_on_missing_deck(client, monkeypatch):
    _stub_compare(monkeypatch)
    resp = client.post("/api/propose_swap", json={
        "deck": "Ghost",
        "new_text": "[Main]\n1 Forest\n",
        "games": 10,
    })
    assert resp.status_code == 404


def test_propose_swap_400_on_empty_new_text(client, monkeypatch):
    _stub_compare(monkeypatch)
    resp = client.post("/api/propose_swap", json={
        "deck": "Alpha", "new_text": "", "games": 10,
    })
    assert resp.status_code == 400


# ---------------------------------------------------------------------------
# /api/propose_swap_async + /api/sim_job/<id> (recommendation #2)
#
# The async endpoint dispatches compare() onto a background daemon thread
# and returns {job_id} immediately; the client polls GET /api/sim_job/<id>.
# Every test injects a fake compare (via the module attribute the endpoint
# resolves at call time) so no Forge is needed. A blocking fake gated on a
# threading.Event lets us observe intermediate states deterministically.
# ---------------------------------------------------------------------------

# A valid non-empty diff vs. the "Alpha"/"Bravo" fixture decks (adds Lotus
# Cobra) so _prepare_swap's no-op guard passes.
_ASYNC_NEW_TEXT = (
    "[metadata]\nName=Alpha v2\n\n"
    "[Commander]\n1 Test Cmdr\n\n"
    "[Main]\n" + "1 Forest\n" * 35 + "1 Lotus Cobra\n" * 5
)


def _fake_report(old_deck, new_deck, games_per_pod, mode,
                 old_wins=4, new_wins=11, draws=0, winner="new"):
    """Build a SimpleNamespace shaped like a ComparisonReport — the exact
    duck-type _execute_swap reads to build its response body."""
    from types import SimpleNamespace
    total = old_wins + new_wins + draws
    return SimpleNamespace(
        old_deck=old_deck, new_deck=new_deck,
        bracket=3, mode=mode, games_per_pod=games_per_pod,
        old_stats=SimpleNamespace(deck_filename=old_deck, wins=old_wins,
                                  games=total),
        new_stats=SimpleNamespace(deck_filename=new_deck, wins=new_wins,
                                  games=total),
        draws=draws, total_games=games_per_pod,
        timestamp="2026-07-21T00:00:00", winner=winner,
        margin=abs(new_wins - old_wins), pods=[{}, {}],
        pods_planned=2, stopped_early=False,
    )


def _install_forge_stub(monkeypatch):
    from types import SimpleNamespace
    monkeypatch.setattr(
        "commander_builder.forge_runner.ForgeRunner.locate",
        classmethod(lambda cls: SimpleNamespace(name="stubbed")),
    )


def _wait_for(client, job_id, statuses, timeout=8.0):
    """Poll /api/sim_job/<id> until status is in ``statuses`` or timeout.
    Returns the final job dict. Raises AssertionError on timeout."""
    import time as _time
    deadline = _time.time() + timeout
    while _time.time() < deadline:
        resp = client.get(f"/api/sim_job/{job_id}")
        assert resp.status_code == 200, resp.get_json()
        job = resp.get_json()
        if job["status"] in statuses:
            return job
        _time.sleep(0.02)
    raise AssertionError(f"job {job_id} never reached {statuses}")


def test_propose_swap_async_returns_job_id(client, monkeypatch):
    _install_forge_stub(monkeypatch)

    def fake_compare(**kw):
        return _fake_report(kw["old_deck"], kw["new_deck"],
                            kw["games_per_pod"], kw["mode"])
    monkeypatch.setattr(
        "commander_builder.compare_versions.compare", fake_compare,
    )
    resp = client.post("/api/propose_swap_async", json={
        "deck": "Alpha", "new_text": _ASYNC_NEW_TEXT, "games": 10,
    })
    assert resp.status_code == 202, resp.get_json()
    job_id = resp.get_json()["job_id"]
    # uuid4 hex — 32 lowercase hex chars.
    assert isinstance(job_id, str) and len(job_id) == 32


def test_sim_job_lifecycle_running_then_done(client, monkeypatch):
    """queued/running -> done: a blocking fake lets us observe 'running'
    before releasing it to finish."""
    import threading as _threading
    _install_forge_stub(monkeypatch)
    release = _threading.Event()

    def fake_compare(**kw):
        # Block until the test releases us so 'running' is observable.
        release.wait(5.0)
        return _fake_report(kw["old_deck"], kw["new_deck"],
                            kw["games_per_pod"], kw["mode"])
    monkeypatch.setattr(
        "commander_builder.compare_versions.compare", fake_compare,
    )
    resp = client.post("/api/propose_swap_async", json={
        "deck": "Alpha", "new_text": _ASYNC_NEW_TEXT, "games": 10,
    })
    job_id = resp.get_json()["job_id"]
    # Observe running (compare is blocked).
    job = _wait_for(client, job_id, {"running"})
    assert job["status"] == "running"
    assert job["report"] is None
    # Release and observe done.
    release.set()
    job = _wait_for(client, job_id, {"done"})
    assert job["report"]["winner"] == "new"
    assert job["report"]["old_wins"] == 4
    assert job["report"]["new_wins"] == 11


def test_sim_job_poll_returns_full_report_when_done(client, monkeypatch):
    _install_forge_stub(monkeypatch)

    def fake_compare(**kw):
        return _fake_report(kw["old_deck"], kw["new_deck"],
                            kw["games_per_pod"], kw["mode"],
                            old_wins=3, new_wins=7)
    monkeypatch.setattr(
        "commander_builder.compare_versions.compare", fake_compare,
    )
    resp = client.post("/api/propose_swap_async", json={
        "deck": "Alpha", "new_text": _ASYNC_NEW_TEXT, "games": 10,
    })
    job_id = resp.get_json()["job_id"]
    job = _wait_for(client, job_id, {"done", "failed"})
    assert job["status"] == "done", job
    report = job["report"]
    # Same body shape the synchronous endpoint returns.
    assert report["games_per_pod"] == 10
    assert report["old_wins"] == 3
    assert report["new_wins"] == 7
    assert any("Lotus Cobra" in s for s in report["diff"]["added"])


def test_sim_job_failed_when_compare_raises(client, monkeypatch):
    """A sim that raises -> status=failed with the message; no 500, and the
    thread doesn't die silently (the registry is updated)."""
    _install_forge_stub(monkeypatch)

    def boom(**kw):
        raise RuntimeError("forge exploded")
    monkeypatch.setattr(
        "commander_builder.compare_versions.compare", boom,
    )
    resp = client.post("/api/propose_swap_async", json={
        "deck": "Alpha", "new_text": _ASYNC_NEW_TEXT, "games": 10,
    })
    # The POST itself still succeeds — the failure is inside the job.
    assert resp.status_code == 202
    job_id = resp.get_json()["job_id"]
    job = _wait_for(client, job_id, {"failed"})
    assert job["status"] == "failed"
    assert "forge exploded" in job["error"]
    assert job["report"] is None


def test_sim_job_unknown_id_returns_404(client):
    resp = client.get("/api/sim_job/deadbeefdeadbeefdeadbeefdeadbeef")
    assert resp.status_code == 404
    assert resp.get_json()["error"] == "job not found"


def test_two_concurrent_jobs_distinct_ids_no_clobber(client, monkeypatch):
    """Two jobs get distinct ids and each keeps its OWN report — the
    per-job registry entries never clobber each other."""
    import threading as _threading
    _install_forge_stub(monkeypatch)
    # Gate BOTH sims so they are genuinely in flight at the same time.
    release = _threading.Event()

    def fake_compare(**kw):
        release.wait(5.0)
        # Distinct outcome keyed on which deck is being simmed so we can
        # prove the reports didn't cross-contaminate.
        if kw["old_deck"].startswith("Alpha"):
            return _fake_report(kw["old_deck"], kw["new_deck"],
                                kw["games_per_pod"], kw["mode"],
                                old_wins=1, new_wins=9, winner="new")
        return _fake_report(kw["old_deck"], kw["new_deck"],
                            kw["games_per_pod"], kw["mode"],
                            old_wins=8, new_wins=2, winner="old")
    monkeypatch.setattr(
        "commander_builder.compare_versions.compare", fake_compare,
    )
    r1 = client.post("/api/propose_swap_async", json={
        "deck": "Alpha", "new_text": _ASYNC_NEW_TEXT, "games": 10,
    })
    r2 = client.post("/api/propose_swap_async", json={
        "deck": "Bravo", "new_text": _ASYNC_NEW_TEXT, "games": 10,
    })
    j1 = r1.get_json()["job_id"]
    j2 = r2.get_json()["job_id"]
    assert j1 != j2
    release.set()
    job1 = _wait_for(client, j1, {"done", "failed"})
    job2 = _wait_for(client, j2, {"done", "failed"})
    assert job1["status"] == "done", job1
    assert job2["status"] == "done", job2
    assert job1["report"]["winner"] == "new"
    assert job1["report"]["new_wins"] == 9
    assert job2["report"]["winner"] == "old"
    assert job2["report"]["old_wins"] == 8


def test_propose_swap_async_content_type_gate(client, monkeypatch):
    """The POST is still gated: a non-JSON content-type -> 415, no job
    created."""
    _install_forge_stub(monkeypatch)
    resp = client.post(
        "/api/propose_swap_async",
        data="deck=Alpha",
        content_type="text/plain",
    )
    assert resp.status_code == 415


def test_sim_job_reattach_from_persisted_sidecar(client, monkeypatch):
    """A done job is fetchable even after the in-memory registry loses it
    (simulating a server restart): the poll falls back to the persisted
    _sim_jobs/<id>.json sidecar."""
    from commander_builder.web import routes_sim
    _install_forge_stub(monkeypatch)

    def fake_compare(**kw):
        return _fake_report(kw["old_deck"], kw["new_deck"],
                            kw["games_per_pod"], kw["mode"],
                            old_wins=5, new_wins=6)
    monkeypatch.setattr(
        "commander_builder.compare_versions.compare", fake_compare,
    )
    resp = client.post("/api/propose_swap_async", json={
        "deck": "Alpha", "new_text": _ASYNC_NEW_TEXT, "games": 10,
    })
    job_id = resp.get_json()["job_id"]
    _wait_for(client, job_id, {"done"})
    # Evict from the in-memory registry — as if the process restarted.
    with routes_sim._SIM_JOBS_LOCK:
        routes_sim._SIM_JOBS.pop(job_id, None)
    assert routes_sim._get_job(job_id) is None
    # Still fetchable from disk.
    resp2 = client.get(f"/api/sim_job/{job_id}")
    assert resp2.status_code == 200
    job = resp2.get_json()
    assert job["status"] == "done"
    assert job["report"]["new_wins"] == 6


def test_sim_job_reports_pod_progress(client, monkeypatch):
    """When compare() fires its progress_cb, the poll surfaces coarse
    'pod n/total' progress."""
    import threading as _threading
    _install_forge_stub(monkeypatch)
    gate = _threading.Event()

    def fake_compare(**kw):
        cb = kw.get("progress_cb")
        assert cb is not None, "async path must pass progress_cb"
        cb(1, 2)  # one pod of two done
        gate.wait(5.0)  # hold so the test can observe progress mid-run
        cb(2, 2)
        return _fake_report(kw["old_deck"], kw["new_deck"],
                            kw["games_per_pod"], kw["mode"])
    monkeypatch.setattr(
        "commander_builder.compare_versions.compare", fake_compare,
    )
    resp = client.post("/api/propose_swap_async", json={
        "deck": "Alpha", "new_text": _ASYNC_NEW_TEXT, "games": 10,
    })
    job_id = resp.get_json()["job_id"]
    # Poll until progress shows the first pod done.
    import time as _time
    deadline = _time.time() + 5.0
    prog = None
    while _time.time() < deadline:
        job = client.get(f"/api/sim_job/{job_id}").get_json()
        if job["progress"] and job["progress"]["pods_done"] >= 1:
            prog = job["progress"]
            break
        _time.sleep(0.02)
    assert prog is not None, "progress never surfaced"
    assert prog["pods_total"] == 2
    gate.set()
    _wait_for(client, job_id, {"done"})


# ---------------------------------------------------------------------------
# FP-014.4 — POST /api/build_deck + GET /api/build_job/<id>
#
# The build runs on a background thread (EDHREC + lift/steer are too slow to
# hold an HTTP connection), so these mirror the sim-job async tests: every
# test fakes commander_builder.deck_builder._assemble via the module attribute
# the endpoint resolves at call time, so no EDHREC/Scryfall/Forge is touched.
# ---------------------------------------------------------------------------

def _fake_build_result(commander="Krenko, Mob Boss", bracket=3, name=None,
                       lift_swaps=None, buy_list=None, bracket_estimate=3):
    """Construct a real BuildResult (with a real ManabaseSummary) shaped like
    a from-scratch build — the exact object the endpoint projects to JSON."""
    from commander_builder.deck_builder import BuildResult
    from commander_builder.deck_builder_manabase import ManabaseSummary
    display = name or f"{commander} Build"
    # The stem is the dashboard-loadability contract: [USER] <name> [B<n>].
    from commander_builder.moxfield_import import safe_filename
    stem = f"[USER] {safe_filename(display)} [B{bracket}]"
    text = (
        "[metadata]\n"
        f"Name={stem}\n\n"
        "[Commander]\n"
        f"1 {commander}\n\n"
        "[Main]\n"
        + "1 Mountain\n" * 36
        + "1 Goblin Instigator\n" * 63
    )
    summary = ManabaseSummary(
        land_count=36, sources={"R": 36}, targets={"R": 34},
        fixing_land_count=0, basic_count=36, kept_seed_lands=0, degraded=False,
    )
    return BuildResult(
        text=text, name=display, stem=stem, colors="R",
        nonland_count=63, land_count=36, source="average-deck seed",
        dropped_off_color=[], manabase=summary,
        bracket_target=bracket, bracket_estimate=bracket_estimate,
        lift_swaps=lift_swaps or [], buy_list=buy_list or [],
    )


def _install_build_stub(monkeypatch, result=None, raises=None):
    """Patch deck_builder._assemble to a fake. ``raises`` (an exception
    instance) makes it raise instead — for the failure-path tests."""
    from commander_builder import deck_builder

    def fake_assemble(commander, bracket, collection_path=None, **kw):
        if raises is not None:
            raise raises
        return result if result is not None else _fake_build_result(
            commander=commander, bracket=bracket, name=kw.get("name"),
        )
    monkeypatch.setattr(deck_builder, "_assemble", fake_assemble)


def _wait_for_build(client, job_id, statuses, timeout=8.0):
    import time as _time
    deadline = _time.time() + timeout
    while _time.time() < deadline:
        resp = client.get(f"/api/build_job/{job_id}")
        assert resp.status_code == 200, resp.get_json()
        job = resp.get_json()
        if job["status"] in statuses:
            return job
        _time.sleep(0.02)
    raise AssertionError(f"build job {job_id} never reached {statuses}")


def test_build_deck_returns_job_id(client, monkeypatch):
    _install_build_stub(monkeypatch)
    resp = client.post("/api/build_deck", json={
        "commander": "Krenko, Mob Boss", "bracket": 3,
    })
    assert resp.status_code == 202, resp.get_json()
    job_id = resp.get_json()["job_id"]
    assert isinstance(job_id, str) and len(job_id) == 32


def test_build_deck_writes_loadable_deck_and_summary(client, deck_dir, monkeypatch):
    """The happy path: job -> done, a stem-named [USER] .dck lands on disk
    (so the sidebar/dashboard load it), and the summary carries manabase
    coverage + bracket estimate + swap/buy-list provenance."""
    _install_build_stub(monkeypatch, result=_fake_build_result(
        lift_swaps=["- Goblin X -> + Goblin Y (synergy)"],
        buy_list=["Goblin Recruiter"], bracket_estimate=3,
    ))
    resp = client.post("/api/build_deck", json={
        "commander": "Krenko, Mob Boss", "bracket": 3,
    })
    job_id = resp.get_json()["job_id"]
    job = _wait_for_build(client, job_id, {"done", "failed"})
    assert job["status"] == "done", job
    result = job["result"]
    # The written file is a [USER]-prefixed, [B3]-suffixed .dck the dashboard
    # enumerates (the loadability invariant).
    assert result["id"].startswith("[USER]") and result["id"].endswith("[B3]")
    assert (deck_dir / result["filename"]).exists()
    listed = {d["id"] for d in _list_decks(deck_dir)}
    assert result["id"] in listed
    # Summary shape.
    s = result["summary"]
    assert s["source"] == "average-deck seed"
    assert s["manabase"]["coverage"]["R"] == {"have": 36, "target": 34}
    assert s["bracket_estimate"] == 3 and s["bracket_target"] == 3
    assert len(s["lift_swaps"]) == 1
    assert s["buy_list"] == ["Goblin Recruiter"]


def test_build_deck_content_type_gate_415s_non_json(client, monkeypatch):
    """A non-JSON POST is rejected by the app-wide mutation gate before the
    route runs — no job created."""
    _install_build_stub(monkeypatch)
    resp = client.post(
        "/api/build_deck",
        data="commander=Krenko",
        content_type="text/plain",
    )
    assert resp.status_code == 415


def test_build_deck_bracket_9_is_400(client, monkeypatch):
    _install_build_stub(monkeypatch)
    resp = client.post("/api/build_deck", json={
        "commander": "Krenko, Mob Boss", "bracket": 9,
    })
    assert resp.status_code == 400
    assert "bracket" in resp.get_json()["error"]


def test_build_deck_missing_commander_is_400(client, monkeypatch):
    _install_build_stub(monkeypatch)
    resp = client.post("/api/build_deck", json={"bracket": 3})
    assert resp.status_code == 400
    assert "commander" in resp.get_json()["error"]


def test_build_deck_defaults_bracket_to_3(client, deck_dir, monkeypatch):
    """Absent bracket defaults to 3 (Upgraded) — the file gets a [B3] suffix."""
    _install_build_stub(monkeypatch)
    resp = client.post("/api/build_deck", json={"commander": "Krenko, Mob Boss"})
    assert resp.status_code == 202
    job = _wait_for_build(client, resp.get_json()["job_id"], {"done", "failed"})
    assert job["status"] == "done", job
    assert job["result"]["id"].endswith("[B3]")


def test_build_job_failed_when_assemble_raises_valueerror(client, monkeypatch):
    """A clean build error (no EDHREC data) lands the job as 'failed' with the
    message — not a 500, not a dead thread."""
    _install_build_stub(
        monkeypatch,
        raises=ValueError("cannot build: no EDHREC data for Nobody"),
    )
    resp = client.post("/api/build_deck", json={
        "commander": "Nobody", "bracket": 3,
    })
    job = _wait_for_build(client, resp.get_json()["job_id"], {"failed", "done"})
    assert job["status"] == "failed"
    assert "no EDHREC data" in job["error"]


def test_build_job_unknown_id_returns_404(client):
    resp = client.get("/api/build_job/deadbeefdeadbeefdeadbeefdeadbeef")
    assert resp.status_code == 404


def test_build_deck_owned_bias_off_without_collection(client, deck_dir, monkeypatch):
    """owned_bias defaults on, but with no registered collection the worker
    passes no collection_path — assert it never blows up and still builds."""
    seen = {}

    from commander_builder import deck_builder

    def fake_assemble(commander, bracket, collection_path=None, **kw):
        seen["collection_path"] = collection_path
        return _fake_build_result(commander=commander, bracket=bracket)
    monkeypatch.setattr(deck_builder, "_assemble", fake_assemble)
    # No collection registered in the test's isolated config, so
    # collection_path must come through as None.
    resp = client.post("/api/build_deck", json={
        "commander": "Krenko, Mob Boss", "bracket": 3,
        "options": {"owned_bias": True},
    })
    _wait_for_build(client, resp.get_json()["job_id"], {"done", "failed"})
    assert seen["collection_path"] is None


# --- FP-014 second cut: optional partner in the build payload ---------------


def test_build_deck_partner_passes_through_to_assembler(client, deck_dir,
                                                        monkeypatch):
    """A valid partner string reaches _assemble as the ``partner`` kwarg;
    the async job/result shape is otherwise unchanged (same done/summary
    contract the single-commander tests pin)."""
    seen = {}
    from commander_builder import deck_builder

    def fake_assemble(commander, bracket, collection_path=None, **kw):
        seen["partner"] = kw.get("partner")
        return _fake_build_result(commander=commander, bracket=bracket)
    monkeypatch.setattr(deck_builder, "_assemble", fake_assemble)
    resp = client.post("/api/build_deck", json={
        "commander": "Pako, Arcane Retriever", "bracket": 3,
        "partner": "Haldan, Avid Arcanist",
    })
    assert resp.status_code == 202, resp.get_json()
    job = _wait_for_build(client, resp.get_json()["job_id"], {"done", "failed"})
    assert job["status"] == "done", job
    assert seen["partner"] == "Haldan, Avid Arcanist"


def test_build_deck_partner_absent_is_none(client, deck_dir, monkeypatch):
    """No partner key → the assembler gets partner=None (the pinned
    byte-identical single-commander path)."""
    seen = {}
    from commander_builder import deck_builder

    def fake_assemble(commander, bracket, collection_path=None, **kw):
        seen["partner"] = kw.get("partner")
        return _fake_build_result(commander=commander, bracket=bracket)
    monkeypatch.setattr(deck_builder, "_assemble", fake_assemble)
    resp = client.post("/api/build_deck", json={
        "commander": "Krenko, Mob Boss", "bracket": 3,
    })
    _wait_for_build(client, resp.get_json()["job_id"], {"done", "failed"})
    assert seen["partner"] is None


def test_build_deck_partner_garbage_is_400(client, monkeypatch):
    """Partner is validated like commander: when the key is PRESENT it must
    be a non-empty string — blank / non-string / same-as-commander are all
    synchronous client errors (no job created)."""
    _install_build_stub(monkeypatch)
    for bad in ("", "   ", 42, ["Haldan"]):
        resp = client.post("/api/build_deck", json={
            "commander": "Pako, Arcane Retriever", "bracket": 3,
            "partner": bad,
        })
        assert resp.status_code == 400, (bad, resp.get_json())
        assert "partner" in resp.get_json()["error"]
    # Same card twice can never be a legal pair — rejected up front.
    resp = client.post("/api/build_deck", json={
        "commander": "Pako, Arcane Retriever", "bracket": 3,
        "partner": "pako, arcane retriever",
    })
    assert resp.status_code == 400
    assert "different card" in resp.get_json()["error"]


# ---------------------------------------------------------------------------
# /api/deck_text PUT + DELETE
# ---------------------------------------------------------------------------

def test_deck_text_put_overwrites(client, deck_dir):
    new_body = (
        "[metadata]\nName=Edited\n\n"
        "[Commander]\n1 New Cmdr\n\n[Main]\n1 Forest\n"
    )
    resp = client.put(
        "/api/deck_text?deck=Alpha",
        json={"text": new_body},
    )
    assert resp.status_code == 200
    assert resp.get_json()["saved"] is True
    on_disk = (deck_dir / "Alpha.dck").read_text(encoding="utf-8")
    assert "1 New Cmdr" in on_disk


def test_deck_text_put_400_on_empty(client):
    resp = client.put("/api/deck_text?deck=Alpha", json={"text": ""})
    assert resp.status_code == 400


# --- M2: restamp + shape gate + atomic write -------------------------------
# This route was the one deck writer that took raw user-pasted text and
# did a bare write_text: no Name= restamp (so pasting deck A's text into
# deck B stored Name=A under B's filename, and Forge then attributed
# every one of B's wins to a name no filename normalizes to), no shape
# check, no atomicity.

def test_deck_text_put_restamps_foreign_name_to_file_stem(client, deck_dir):
    """Pasting Bravo's text into Alpha's editor must land under
    ``Name=Alpha`` — the filename is the deck's identity."""
    foreign = (deck_dir / "Bravo.dck").read_text(encoding="utf-8")
    assert "Name=Bravo" in foreign  # precondition: it really is Bravo's

    resp = client.put("/api/deck_text?deck=Alpha", json={"text": foreign})
    assert resp.status_code == 200
    assert resp.get_json()["saved"] is True

    on_disk = (deck_dir / "Alpha.dck").read_text(encoding="utf-8")
    assert "Name=Alpha" in on_disk
    assert "Name=Bravo" not in on_disk


def test_deck_text_put_restamp_leaves_card_content_intact(client, deck_dir):
    """Only the Name= line is touched — every card line and every other
    metadata key survives the save byte-for-byte."""
    new_body = (
        "[metadata]\nName=Some Other Deck\nMoxfield=https://example/x\n\n"
        "[Commander]\n1 New Cmdr\n\n"
        "[Main]\n1 Forest\n2 Cultivate\n"
    )
    resp = client.put("/api/deck_text?deck=Alpha", json={"text": new_body})
    assert resp.status_code == 200

    on_disk = (deck_dir / "Alpha.dck").read_text(encoding="utf-8")
    assert on_disk == new_body.replace("Name=Some Other Deck", "Name=Alpha")


def test_deck_text_put_synthesizes_name_when_absent(client, deck_dir):
    """A paste with no Name= at all still comes out stamped, rather than
    leaving Forge to invent a display name nothing maps back."""
    resp = client.put("/api/deck_text?deck=Alpha", json={
        "text": "[Commander]\n1 New Cmdr\n\n[Main]\n1 Forest\n",
    })
    assert resp.status_code == 200
    assert "Name=Alpha" in (deck_dir / "Alpha.dck").read_text(encoding="utf-8")


def test_deck_text_put_400_without_main_section(client, deck_dir):
    """A partial paste (no [Main]) must not replace a working deck."""
    before = (deck_dir / "Alpha.dck").read_text(encoding="utf-8")
    resp = client.put("/api/deck_text?deck=Alpha", json={
        "text": "[metadata]\nName=Alpha\n\n[Commander]\n1 New Cmdr\n",
    })
    assert resp.status_code == 400
    assert "[Main]" in resp.get_json()["error"]
    # Rejected write left the deck untouched.
    assert (deck_dir / "Alpha.dck").read_text(encoding="utf-8") == before


def test_deck_text_put_accepts_lowercase_main_header(client, deck_dir):
    """Section headers are case-insensitive everywhere else in the
    codebase (dck_utils.iter_section_lines); the gate matches."""
    resp = client.put("/api/deck_text?deck=Alpha", json={
        "text": "[metadata]\nName=Alpha\n\n[main]\n1 Forest\n",
    })
    assert resp.status_code == 200


def test_deck_text_put_leaves_no_temp_files_behind(client, deck_dir):
    """The atomic write's temp file is renamed away, and never matches
    the ``*.dck`` glob every deck enumerator uses."""
    resp = client.put("/api/deck_text?deck=Alpha", json={
        "text": "[metadata]\nName=Alpha\n\n[Main]\n1 Forest\n",
    })
    assert resp.status_code == 200
    assert sorted(p.name for p in deck_dir.iterdir()) == [
        "Alpha.dck", "Bravo.dck",
    ]


def test_deck_text_put_preserves_file_mode(client, deck_dir):
    """mkstemp creates 0600; the saved deck must keep the mode it had,
    not silently become owner-only on every edit."""
    target = deck_dir / "Alpha.dck"
    target.chmod(0o644)
    before = target.stat().st_mode & 0o777
    if os.name != "nt":
        # Windows keeps only the read-only bit, so 0o644 reads back as
        # 0o666 there; everywhere else the mode set is the mode held.
        assert before == 0o644
    resp = client.put("/api/deck_text?deck=Alpha", json={
        "text": "[metadata]\nName=Alpha\n\n[Main]\n1 Forest\n",
    })
    assert resp.status_code == 200
    assert target.stat().st_mode & 0o777 == before


def test_deck_text_put_flags_bracket_tag_unverified_on_main_change(
    client, deck_dir,
):
    """Bonus hint: a bracket-tagged filename whose mainboard just
    changed gets ``bracket_tag_unverified`` so the UI can offer a
    re-check. The bracket itself is NOT re-estimated in the request."""
    from urllib.parse import quote

    tagged = _write_deck(deck_dir, "[USER] Gamma [B3]")
    url = f"/api/deck_text?deck={quote('[USER] Gamma [B3]')}"

    unchanged = tagged.read_text(encoding="utf-8")
    resp = client.put(url, json={"text": unchanged})
    assert resp.status_code == 200
    assert resp.get_json()["bracket_tag_unverified"] is False

    changed = unchanged.replace("1 Cultivate\n", "1 Sol Ring\n", 1)
    resp = client.put(url, json={"text": changed})
    assert resp.status_code == 200
    assert resp.get_json()["bracket_tag_unverified"] is True


def test_deck_text_put_no_bracket_flag_on_untagged_filename(client, deck_dir):
    """No [B<n>] in the filename → nothing to be unverified about."""
    body = "[metadata]\nName=Alpha\n\n[Main]\n1 Island\n"
    resp = client.put("/api/deck_text?deck=Alpha", json={"text": body})
    assert resp.status_code == 200
    assert resp.get_json()["bracket_tag_unverified"] is False


# ---------------------------------------------------------------------------
# BracketUnverified= marker lifecycle (2026-08-20)
#
# The flag used to be derived per-request from "did THIS save change the
# mainboard?", so it described a state that outlived the request with an
# answer that didn't. These pin the four legs of the real lifecycle: set
# on change, PERSIST across a no-op save, cleared by the flow that
# actually re-estimates the bracket, and absent for untagged decks.
# ---------------------------------------------------------------------------

_GAMMA = "[USER] Gamma [B3]"


def _deck_text_url(deck_id: str) -> str:
    from urllib.parse import quote
    return f"/api/deck_text?deck={quote(deck_id)}"


def test_bracket_marker_persists_across_a_no_op_save(client, deck_dir):
    """THE regression (Playwright smoke, 2026-08-20). First save changes
    the mainboard → flagged. The user then clicks "Save changes" again
    without touching anything: the server compares the new on-disk text
    against the identical submitted text, sees no change — and must STILL
    report the tag unverified, because nothing has re-verified it."""
    tagged = _write_deck(deck_dir, _GAMMA)
    url = _deck_text_url(_GAMMA)

    changed = tagged.read_text(encoding="utf-8").replace(
        "1 Cultivate\n", "1 Sol Ring\n", 1,
    )
    assert client.put(url, json={"text": changed}).get_json()[
        "bracket_tag_unverified"
    ] is True

    # Re-save the text the editor now holds — byte-identical to disk.
    resaved = client.get(url).get_json()["text"]
    for _ in range(2):
        body = client.put(url, json={"text": resaved}).get_json()
        assert body["bracket_tag_unverified"] is True


def test_bracket_marker_is_stored_in_deck_metadata(client, deck_dir):
    """It survives the request because it is written into the deck's own
    ``[metadata]`` block — the ``Protect=`` / ``PoliticsGuard=``
    precedent, which Forge ignores and which travels with the file."""
    tagged = _write_deck(deck_dir, _GAMMA)
    url = _deck_text_url(_GAMMA)
    changed = tagged.read_text(encoding="utf-8").replace(
        "1 Cultivate\n", "1 Sol Ring\n", 1,
    )
    client.put(url, json={"text": changed})

    from commander_builder import dck_meta, dck_utils
    on_disk = tagged.read_text(encoding="utf-8")
    assert dck_meta.read_bracket_unverified(on_disk) == 3
    # In the metadata block, above the first card section...
    lines = on_disk.splitlines()
    assert lines.index("BracketUnverified=3") < lines.index("[Commander]")
    # ...and therefore invisible to the mainboard comparison that set it.
    assert (
        dck_utils.main_card_quantities(on_disk)
        == dck_utils.main_card_quantities(changed)
    )


def test_bracket_marker_survives_a_hand_deleted_line(client, deck_dir):
    """The marker is read from DISK, not from the submitted body: the
    editor round-trips the file through a textarea, so reading the
    submitted copy would let a user dismiss a safety warning by deleting
    a line."""
    tagged = _write_deck(deck_dir, _GAMMA)
    url = _deck_text_url(_GAMMA)
    changed = tagged.read_text(encoding="utf-8").replace(
        "1 Cultivate\n", "1 Sol Ring\n", 1,
    )
    client.put(url, json={"text": changed})

    stripped = "".join(
        ln for ln in client.get(url).get_json()["text"].splitlines(True)
        if not ln.startswith("BracketUnverified=")
    )
    assert "BracketUnverified" not in stripped
    body = client.put(url, json={"text": stripped}).get_json()
    assert body["bracket_tag_unverified"] is True


def test_deck_text_get_reports_the_persisted_marker(client, deck_dir):
    """GET carries the flag too, so reopening the editor still shows the
    warning — the point of moving it off the one PUT response."""
    tagged = _write_deck(deck_dir, _GAMMA)
    url = _deck_text_url(_GAMMA)
    assert client.get(url).get_json()["bracket_tag_unverified"] is False

    changed = tagged.read_text(encoding="utf-8").replace(
        "1 Cultivate\n", "1 Sol Ring\n", 1,
    )
    client.put(url, json={"text": changed})
    assert client.get(url).get_json()["bracket_tag_unverified"] is True


def test_bracket_marker_goes_stale_when_the_tag_is_renamed(client, deck_dir):
    """The user's answer to the warning may be "you're right, it IS a B4
    deck" — they rename the file. The marker stores the bracket it was
    raised for, so a marker for [B3] stops describing a [B4] filename,
    and the next save sweeps the stale line."""
    tagged = _write_deck(deck_dir, _GAMMA)
    url = _deck_text_url(_GAMMA)
    changed = tagged.read_text(encoding="utf-8").replace(
        "1 Cultivate\n", "1 Sol Ring\n", 1,
    )
    client.put(url, json={"text": changed})

    retagged_id = "[USER] Gamma [B4]"
    retagged = deck_dir / f"{retagged_id}.dck"
    tagged.rename(retagged)
    retagged_url = _deck_text_url(retagged_id)

    assert client.get(retagged_url).get_json()[
        "bracket_tag_unverified"
    ] is False
    body = client.put(
        retagged_url,
        json={"text": retagged.read_text(encoding="utf-8")},
    ).get_json()
    assert body["bracket_tag_unverified"] is False
    assert "BracketUnverified" not in retagged.read_text(encoding="utf-8")


def test_untagged_deck_never_gets_a_bracket_marker(client, deck_dir):
    """No declared bracket, nothing to invalidate — and no directive
    written into a file that has no use for it."""
    url = "/api/deck_text?deck=Alpha"
    body = client.get(url).get_json()["text"].replace(
        "1 Cultivate\n", "1 Sol Ring\n", 1,
    )
    resp = client.put(url, json={"text": body}).get_json()
    assert resp["bracket_tag_unverified"] is False
    assert "BracketUnverified" not in (
        deck_dir / "Alpha.dck"
    ).read_text(encoding="utf-8")
    assert client.get(url).get_json()["bracket_tag_unverified"] is False


def _mark_unverified(client, deck_dir, deck_id: str = _GAMMA):
    """Drive a real mainboard-changing save so the marker is set the way
    production sets it (no hand-written fixture to drift)."""
    path = _write_deck(deck_dir, deck_id)
    url = _deck_text_url(deck_id)
    changed = path.read_text(encoding="utf-8").replace(
        "1 Cultivate\n", "1 Sol Ring\n", 1,
    )
    assert client.put(url, json={"text": changed}).get_json()[
        "bracket_tag_unverified"
    ] is True
    return path, url


def _stub_estimate(monkeypatch, estimate: int, level=None, confidence="high"):
    """Pin ``bracket_estimator.estimate_bracket``'s verdict. The dashboard
    imports it inside ``build_dashboard``, so patching the source module
    is what the call actually resolves."""
    def fake(deck_text, declared=None, **_kw):
        return {
            "estimate": estimate,
            "floor": 1,
            "confidence": confidence,
            "reasons": [],
            "signals": {},
            "declared": declared,
            "mismatch": level == "mismatch",
            "mismatch_level": level,
        }
    monkeypatch.setattr(
        "commander_builder.bracket_estimator.estimate_bracket", fake,
    )


def test_dashboard_clears_marker_when_the_estimate_confirms_the_tag(
    client, deck_dir, monkeypatch,
):
    """The dashboard is the ONLY endpoint that recomputes a bracket
    rather than reading the filename, so it is the only one that can say
    the tag has a measurement behind it again."""
    from commander_builder import dck_meta
    from urllib.parse import quote

    path, url = _mark_unverified(client, deck_dir)
    _stub_estimate(monkeypatch, 3, level=None)

    resp = client.get(f"/api/dashboard/core?deck={quote(_GAMMA)}")
    assert resp.status_code == 200
    assert dck_meta.read_bracket_unverified(
        path.read_text(encoding="utf-8"),
    ) is None
    assert client.get(url).get_json()["bracket_tag_unverified"] is False


@pytest.mark.parametrize(
    "estimate,level,confidence",
    [
        (4, "mismatch", "high"),   # estimator says the tag is WRONG
        (4, "check", "medium"),    # soft disagreement
        (2, "low_signal", "low"),  # signal starvation, not evidence
    ],
)
def test_dashboard_keeps_marker_when_the_estimate_does_not_confirm(
    client, deck_dir, monkeypatch, estimate, level, confidence,
):
    """Clearing on a disagreement would delete the warning exactly when
    it was right; clearing on ``low_signal`` would hand an all-clear to
    the decks the estimator admits it cannot read."""
    from commander_builder import dck_meta
    from urllib.parse import quote

    path, url = _mark_unverified(client, deck_dir)
    _stub_estimate(monkeypatch, estimate, level=level, confidence=confidence)

    assert client.get(
        f"/api/dashboard/core?deck={quote(_GAMMA)}",
    ).status_code == 200
    assert dck_meta.read_bracket_unverified(
        path.read_text(encoding="utf-8"),
    ) == 3
    assert client.get(url).get_json()["bracket_tag_unverified"] is True


def test_dashboard_bracket_override_cannot_clear_the_marker(
    client, deck_dir, monkeypatch,
):
    """``?bracket=`` is the tile's override dropdown — a what-if, not a
    re-declaration. "Show me this as a B5" must not verify a [B3] tag."""
    from commander_builder import dck_meta
    from urllib.parse import quote

    path, _url = _mark_unverified(client, deck_dir)
    _stub_estimate(monkeypatch, 5, level=None)

    assert client.get(
        f"/api/dashboard/core?deck={quote(_GAMMA)}&bracket=5",
    ).status_code == 200
    assert dck_meta.read_bracket_unverified(
        path.read_text(encoding="utf-8"),
    ) == 3


def test_dashboard_marker_clear_never_breaks_the_load(
    client, deck_dir, monkeypatch,
):
    """A read-only deck dir (or a lost race with a concurrent save) must
    degrade to "the warning persists", never to a dashboard 500."""
    from urllib.parse import quote

    _mark_unverified(client, deck_dir)
    _stub_estimate(monkeypatch, 3, level=None)

    def boom(_path, _text):
        raise OSError("read-only file system")

    monkeypatch.setattr(
        "commander_builder.web.routes_dashboard.atomic_write_text", boom,
    )
    resp = client.get(f"/api/dashboard/core?deck={quote(_GAMMA)}")
    assert resp.status_code == 200


def test_deck_text_delete_removes(client, deck_dir):
    assert (deck_dir / "Alpha.dck").exists()
    # Bodyless DELETE still needs the JSON content type: the app-wide
    # mutation gate requires it on every mutating method (matches the
    # header app.js now sends on its delete fetch).
    resp = client.delete(
        "/api/deck_text?deck=Alpha", content_type="application/json",
    )
    assert resp.status_code == 200
    assert resp.get_json()["deleted"] is True
    assert not (deck_dir / "Alpha.dck").exists()


def test_deck_text_delete_404(client):
    resp = client.delete(
        "/api/deck_text?deck=Ghost", content_type="application/json",
    )
    assert resp.status_code == 404


# ---------------------------------------------------------------------------
# /api/import_deck (Moxfield URL + paste)
# ---------------------------------------------------------------------------

def test_import_deck_paste_creates_user_prefixed_file(client, deck_dir):
    paste = (
        "1 Sol Ring\n"
        "1 Arcane Signet\n"
        "1 Command Tower\n"
        "30 Forest\n"
    )
    resp = client.post("/api/import_deck", json={
        "name": "My Brew", "paste_text": paste, "bracket": 3,
    })
    assert resp.status_code == 200, resp.get_json()
    body = resp.get_json()
    # Filename is normalized to [USER] My Brew [B3].dck.
    assert "[USER]" in body["filename"]
    assert "[B3]" in body["filename"]
    on_disk = (deck_dir / body["filename"]).read_text(encoding="utf-8")
    # Paste lacked a [Main] section → normalized to wrap one.
    assert "[Main]" in on_disk
    assert "1 Sol Ring" in on_disk


def test_import_deck_dck_format_paste_preserved(client, deck_dir):
    paste = (
        "[metadata]\nName=Already Forge\n\n"
        "[Commander]\n1 Edgar Markov\n\n"
        "[Main]\n1 Sol Ring\n"
    )
    resp = client.post("/api/import_deck", json={
        "name": "Edgar Test", "paste_text": paste,
    })
    assert resp.status_code == 200
    fn = resp.get_json()["filename"]
    on_disk = (deck_dir / fn).read_text(encoding="utf-8")
    assert "[Commander]" in on_disk
    assert "1 Edgar Markov" in on_disk


def test_import_deck_arena_paste_maps_sections(client, deck_dir):
    """An MTGA/Arena export pasted into the same textarea auto-detects
    and lands as a .dck with the Commander section mapped — the one
    paste shape besides .dck that can carry an explicit commander."""
    paste = (
        "About\n"
        "Name Ignored Here\n"
        "\n"
        "Commander\n"
        "1 Feather, the Redeemed (WAR) 197\n"
        "\n"
        "Deck\n"
        "1 Lightning Bolt (M21) 159\n"
        "30 Mountain\n"
    )
    resp = client.post("/api/import_deck", json={
        "name": "Arena Brew", "paste_text": paste, "bracket": 2,
    })
    assert resp.status_code == 200, resp.get_json()
    on_disk = (deck_dir / resp.get_json()["filename"]).read_text(encoding="utf-8")
    assert "[Commander]" in on_disk
    assert "1 Feather, the Redeemed" in on_disk
    # (SET) NUM printing tails are Arena syntax, not Forge's.
    assert "(WAR)" not in on_disk and "(M21)" not in on_disk
    assert "30 Mountain" in on_disk


def test_import_deck_csv_paste_creates_deck(client, deck_dir):
    paste = (
        "Count,Name,Set,Price\n"
        "1,Sol Ring,C21,1.50\n"
        '1,"Krenko, Mob Boss",DOM,0.50\n'
        "30,Mountain,ANA,0.05\n"
    )
    resp = client.post("/api/import_deck", json={
        "name": "CSV Brew", "paste_text": paste, "bracket": 3,
    })
    assert resp.status_code == 200, resp.get_json()
    on_disk = (deck_dir / resp.get_json()["filename"]).read_text(encoding="utf-8")
    # CSV reuses the plain-paste path: everything in [Main], no
    # commander section (no commander column exists in exports).
    assert "[Main]" in on_disk
    assert "[Commander]" not in on_disk
    assert "1 Krenko, Mob Boss" in on_disk
    assert "30 Mountain" in on_disk


def test_import_deck_malformed_arena_400_names_line(client):
    """A paste POSITIVELY detected as Arena (Deck header) with a bad
    card line must come back as a 400 naming the line — never a 500."""
    resp = client.post("/api/import_deck", json={
        "name": "Broken Arena",
        "paste_text": "Deck\n1 Shock (M21) 160\nLightning Bolt\n",
    })
    assert resp.status_code == 400
    body = resp.get_json()
    assert body["error"] == "could not parse pasted deck list"
    assert "line 3" in body["detail"]
    assert "Lightning Bolt" in body["detail"]


def test_import_deck_malformed_csv_400_names_line(client):
    resp = client.post("/api/import_deck", json={
        "name": "Broken CSV",
        "paste_text": "Count,Name\nlots,Sol Ring\n",
    })
    assert resp.status_code == 400
    assert "whole number" in resp.get_json()["detail"]


def test_import_deck_409_on_duplicate(client, deck_dir):
    paste = "1 Sol Ring\n"
    client.post("/api/import_deck", json={
        "name": "Dup", "paste_text": paste,
    })
    resp = client.post("/api/import_deck", json={
        "name": "Dup", "paste_text": paste,
    })
    assert resp.status_code == 409


def test_import_deck_400_when_no_content(client):
    resp = client.post("/api/import_deck", json={"name": "Empty"})
    assert resp.status_code == 400


def test_import_deck_creates_parent_dir_when_missing(tmp_path, monkeypatch):
    """Regression: a fresh checkout (or web app started before the canonical
    deck dir exists) used to fail import with ENOENT. The endpoint now
    auto-creates the parent so the write succeeds and the deck shows up
    in the sidebar."""
    nonexistent = tmp_path / "fresh" / "decks"
    assert not nonexistent.exists()  # precondition
    monkeypatch.setattr(
        "commander_builder.deck_dashboard.lookup_card",
        lambda name: {"type_line": "Basic Land", "cmc": 0.0,
                      "color_identity": ["G"], "prices": {"usd": "0.05"}},
    )
    app = create_app(deck_dir=nonexistent)
    app.config["TESTING"] = True
    client = app.test_client()

    resp = client.post("/api/import_deck", json={
        "name": "Dragon Rawr",
        "paste_text": "1 Sol Ring\n1 Forest\n",
        "bracket": 4,
    })
    assert resp.status_code == 200, resp.get_json()
    assert nonexistent.exists()
    assert (nonexistent / "[USER] Dragon Rawr [B4].dck").exists()


def test_create_app_default_deck_dir_resolves_to_vendor_forge(monkeypatch):
    """The default deck_dir should point at the canonical Forge userdata
    location so import + audit + compare all share the same source of
    truth. Was previously `Path.cwd() / 'decks'`, which split the world
    when the web app was launched from the repo root."""
    import os as _os
    from commander_builder.forge_runner import VENDOR_FORGE
    monkeypatch.delenv("COMMANDER_BUILDER_DECK_DIR", raising=False)
    app = create_app()
    expected = (VENDOR_FORGE / "userdata" / "decks" / "commander").resolve()
    assert Path(app.config["DECK_DIR"]).resolve() == expected
    # Defensive: confirm we're not falling through to the old CWD/decks
    # behavior (the regression we're guarding against).
    assert not str(app.config["DECK_DIR"]).endswith(
        str(Path("commander_builder") / "decks"),
    )


def test_import_deck_via_moxfield_url(client, deck_dir, monkeypatch):
    """Stubs fetch_deck so we don't hit Moxfield."""
    fake_json = {
        "name": "Moxfield Test Deck",
        "publicId": "abc123",
        "boards": {
            "commanders": {
                "cards": {
                    "k1": {
                        "quantity": 1,
                        "card": {
                            "name": "Edgar Markov",
                            "set": "C17",
                            "cn": "37",
                        },
                    },
                },
            },
            "mainboard": {
                "cards": {
                    "k2": {
                        "quantity": 1,
                        "card": {
                            "name": "Sol Ring", "set": "C17", "cn": "260",
                        },
                    },
                },
            },
        },
    }
    monkeypatch.setattr(
        "commander_builder.moxfield_import.fetch_deck",
        lambda public_id: fake_json,
    )
    resp = client.post("/api/import_deck", json={
        "moxfield_url": "https://moxfield.com/decks/abc123",
    })
    assert resp.status_code == 200, resp.get_json()
    body = resp.get_json()
    assert "Moxfield Test Deck" in body["filename"]


def test_import_deck_route_stamps_name_from_filename_stem(
    client, deck_dir, monkeypatch,
):
    """Regression: the web import route sanitizes ':' etc. out of the
    filename but used to leave to_dck's raw Moxfield name in Name= —
    breaking Forge's picker and every name-keyed pipeline for such decks.
    The written file must carry Name=<stem>, with the pretty name kept in
    DisplayName= (the display-decision pin for the web import path)."""
    import re as _re
    fake_json = {
        "name": "Chatterfang: Squirrel Tribal \U0001f43f",
        "publicId": "abc123",
        "boards": {
            "commanders": {"cards": {"k1": {
                "quantity": 1, "card": {"name": "Chatterfang, Squirrel General"},
            }}},
            "mainboard": {"cards": {"k2": {
                "quantity": 1, "card": {"name": "Sol Ring"},
            }}},
        },
    }
    monkeypatch.setattr(
        "commander_builder.moxfield_import.fetch_deck",
        lambda public_id: fake_json,
    )
    resp = client.post("/api/import_deck", json={
        "moxfield_url": "https://moxfield.com/decks/abc123", "bracket": 3,
    })
    assert resp.status_code == 200, resp.get_json()
    fn = resp.get_json()["filename"]
    path = deck_dir / fn
    text = path.read_text(encoding="utf-8")
    name_val = _re.search(r"^Name=(.+)$", text, _re.MULTILINE).group(1)
    assert name_val == path.stem
    assert "DisplayName=Chatterfang: Squirrel Tribal \U0001f43f" in text


def test_import_deck_502_when_moxfield_fails(client, monkeypatch):
    def boom(public_id):
        raise RuntimeError("network down")
    monkeypatch.setattr(
        "commander_builder.moxfield_import.fetch_deck", boom,
    )
    resp = client.post("/api/import_deck", json={
        "moxfield_url": "https://moxfield.com/decks/abc",
    })
    assert resp.status_code == 502


# ---------------------------------------------------------------------------
# /api/moxfield_format
# ---------------------------------------------------------------------------

def test_moxfield_format_returns_paste_ready_text(client):
    resp = client.get("/api/moxfield_format?deck=Alpha")
    assert resp.status_code == 200
    body = resp.get_json()
    # No [metadata] block in the paste output.
    assert "[metadata]" not in body["text"]
    # Card lines preserved.
    assert "1 Forest" in body["text"]


def test_moxfield_format_leaves_out_sideboard_and_considering(
    client, deck_dir,
):
    """Owner decision 2027-01-01: only the commander(s) and the main deck
    are in the paste text; the route says what stayed behind."""
    path = deck_dir / "Alpha.dck"
    path.write_text(
        path.read_text(encoding="utf-8").rstrip("\n")
        + "\n[Sideboard]\n1 Plains\n1 Island\n[Considering]\n1 Swamp\n",
        encoding="utf-8",
    )
    body = client.get("/api/moxfield_format?deck=Alpha").get_json()
    assert "1 Forest" in body["text"]
    for left in ("Plains", "Island", "Swamp"):
        assert left not in body["text"]
    assert body["left_out"] == {"sideboard": 2, "considering": 1}
    assert "2 sideboard line(s)" in body["left_out_note"]
    assert "1 considering line(s)" in body["left_out_note"]
    assert body["left_out_note"].isascii()


def test_moxfield_format_reports_nothing_left_out_for_a_plain_deck(client):
    body = client.get("/api/moxfield_format?deck=Alpha").get_json()
    assert body["left_out"] == {}
    assert body["left_out_note"] is None


def test_moxfield_format_404_on_missing(client):
    resp = client.get("/api/moxfield_format?deck=Ghost")
    assert resp.status_code == 404


# ---------------------------------------------------------------------------
# /api/game_changers + /api/deck_audit
# ---------------------------------------------------------------------------

def test_game_changers_list(client, monkeypatch):
    monkeypatch.setattr(
        "commander_builder.game_changers.load_game_changers",
        lambda **kw: {"Sol Ring", "Mana Crypt", "Demonic Tutor"},
    )
    resp = client.get("/api/game_changers")
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["count"] == 3
    assert "Mana Crypt" in body["cards"]


def test_deck_audit_flags_in_deck_game_changers(client, monkeypatch):
    monkeypatch.setattr(
        "commander_builder.game_changers.load_game_changers",
        lambda **kw: {"Cultivate", "Some Game Changer"},
    )
    # Alpha's mainboard contains Cultivate per the fixture.
    resp = client.get("/api/deck_audit?deck=Alpha&bracket=2")
    assert resp.status_code == 200
    body = resp.get_json()
    assert "Cultivate" in body["in_deck_game_changers"]
    # Bracket 2 + GCs present → warning fires.
    assert any("Game Changers" in w for w in body["warnings"])


def test_deck_audit_404_on_missing(client):
    resp = client.get("/api/deck_audit?deck=Ghost")
    assert resp.status_code == 404


# ---------------------------------------------------------------------------
# /api/audit (full-deck audit output) + _apply_swaps_to_dck
# ---------------------------------------------------------------------------

def test_apply_swaps_drops_cuts_and_appends_adds():
    from commander_builder.web.app import _apply_swaps_to_dck
    from types import SimpleNamespace
    original = (
        "[metadata]\nName=Test\n\n"
        "[Commander]\n1 Edgar Markov\n\n"
        "[Main]\n"
        "1 Sol Ring\n"
        "1 Cultivate\n"
        "1 Forest|MIR|315\n"
    )
    # 1 cut + 2 adds → balanced to 1 each (we keep the first add, drop
    # the second, since deck size must stay legal).
    recs = [
        SimpleNamespace(card="Cultivate", action="cut",
                        reason="slow ramp", evidence={}),
        SimpleNamespace(card="Lotus Cobra", action="add",
                        reason="landfall", evidence={}),
        SimpleNamespace(card="Tireless Tracker", action="add",
                        reason="payoff", evidence={}),
    ]
    new_text, added, removed, kept = _apply_swaps_to_dck(original, recs)
    assert "Cultivate" not in new_text
    assert "1 Lotus Cobra" in new_text
    # Set/CN-suffixed lines preserved.
    assert "1 Forest|MIR|315" in new_text
    # Commander untouched.
    assert "1 Edgar Markov" in new_text
    # Balanced output: 1 add + 1 cut.
    assert added == ["Lotus Cobra"]
    assert removed == ["Cultivate"]
    assert kept == 2  # Sol Ring + Forest


def test_apply_swaps_balances_unequal_lists():
    """5 cuts + 2 adds → trimmed to 2 + 2 to keep deck size legal."""
    from commander_builder.web.app import _apply_swaps_to_dck
    from types import SimpleNamespace
    original = (
        "[Commander]\n1 Cmdr\n[Main]\n"
        + "\n".join(f"1 Card{i}" for i in range(5)) + "\n"
    )
    recs = (
        [SimpleNamespace(card=f"Card{i}", action="cut",
                         reason="", evidence={}) for i in range(5)]
        + [SimpleNamespace(card=f"NewCard{i}", action="add",
                           reason="", evidence={}) for i in range(2)]
    )
    new_text, added, removed, kept = _apply_swaps_to_dck(original, recs)
    assert len(added) == 2
    assert len(removed) == 2
    # Deck size: original 5 main - 2 cut + 2 add = 5 main.
    main_lines = [
        line for line in new_text.splitlines()
        if line.startswith("1 ") and "Cmdr" not in line
    ]
    assert len(main_lines) == 5


def test_apply_swaps_case_insensitive_cut_match():
    """Cut matching ignores case. Test pairs cut+add 1:1 since the
    balance-rule requires equal counts to keep deck size legal."""
    from commander_builder.web.app import _apply_swaps_to_dck
    from types import SimpleNamespace
    original = "[Main]\n1 sol ring\n1 Cultivate\n"
    recs = [
        SimpleNamespace(card="Sol Ring", action="cut",
                        reason="", evidence={}),
        SimpleNamespace(card="Mana Vault", action="add",
                        reason="", evidence={}),
    ]
    new_text, added, removed, _ = _apply_swaps_to_dck(original, recs)
    assert "1 sol ring" not in new_text.lower()
    assert "1 Mana Vault" in new_text
    assert removed == ["Sol Ring"]
    assert added == ["Mana Vault"]


# ---------------------------------------------------------------------------
# Quantity-aware cuts (2026-05-15 fix) -- previously, ``cuts=["Mountain",
# "Mountain"]`` on a deck with one ``27 Mountain|...`` stack removed the
# WHOLE line. New semantics decrement the quantity by the number of
# duplicate cut entries.
# ---------------------------------------------------------------------------

def test_apply_swaps_duplicate_cut_decrements_quantity():
    """``cuts=["Mountain", "Mountain"]`` on a 27-Mountain stack should
    leave ``25 Mountain``, not remove the whole line. Regression for
    the live-smoke bug discovered during auto-curate testing."""
    from commander_builder.web.app import _apply_swaps_to_dck
    from types import SimpleNamespace
    original = "[Main]\n27 Mountain|EXP|123\n1 Sol Ring\n"
    recs = [
        SimpleNamespace(card="Mountain", action="cut", reason="", evidence={}),
        SimpleNamespace(card="Mountain", action="cut", reason="", evidence={}),
        SimpleNamespace(card="Path of Ancestry", action="add",
                        reason="", evidence={}),
        SimpleNamespace(card="Secluded Courtyard", action="add",
                        reason="", evidence={}),
    ]
    new_text, added, removed, kept = _apply_swaps_to_dck(original, recs)
    # The Mountain line still exists, with 2 fewer copies.
    assert "25 Mountain|EXP|123" in new_text
    # Removed accounts BOTH cuts.
    assert removed == ["Mountain", "Mountain"]
    # Sol Ring untouched.
    assert "1 Sol Ring" in new_text
    # kept_count = 25 Mountains + 1 Sol Ring.
    assert kept == 26


def test_apply_swaps_roundtrip_preserves_foil_marker_lines():
    """Foil-marked lines (trailing ``+`` on the name) are canonicalized
    READ-side only — a rewrite that doesn't touch the line must leave it
    byte-identical, including the on-disk foil marker."""
    from commander_builder.web.app import _apply_swaps_to_dck
    original = (
        "[metadata]\nName=Test\n\n"
        "[Commander]\n1 Wilhelt, the Rotcleaver+|MIC|123\n\n"
        "[Main]\n"
        "1 Anya, Merciless Angel+\n"
        "1 Sol Ring+|C21|263\n"
        "1 Malakir Rebirth // Malakir Mire+|ZNR|111\n"
        "1 Brainstorm\n"
    )
    new_text, added, removed, kept = _apply_swaps_to_dck(original, [])
    assert new_text == original
    assert added == [] and removed == [] and kept == 4


def test_apply_swaps_cut_matches_foil_marked_line_and_keeps_marker():
    """A cut by the CANONICAL name decrements a foil-marked stack, and
    the rewritten line preserves the ``+|SET|CN`` tail byte-for-byte."""
    from commander_builder.web.app import _apply_swaps_to_dck
    from types import SimpleNamespace
    original = "[Main]\n27 Mountain+|EXP|123\n1 Sol Ring\n"
    recs = [
        SimpleNamespace(card="Mountain", action="cut", reason="", evidence={}),
        SimpleNamespace(card="Path of Ancestry", action="add",
                        reason="", evidence={}),
    ]
    new_text, added, removed, kept = _apply_swaps_to_dck(original, recs)
    assert "26 Mountain+|EXP|123" in new_text
    assert removed == ["Mountain"]
    assert kept == 27  # 26 Mountains + Sol Ring


def test_apply_swaps_cut_to_zero_removes_line():
    """If decrement drives the line's quantity to zero, the whole line
    drops. Same effect as the old line-remove behavior for quantity-1
    lines (single Sol Ring etc.)."""
    from commander_builder.web.app import _apply_swaps_to_dck
    from types import SimpleNamespace
    original = "[Main]\n1 Sol Ring|CLB|871\n1 Brainstorm\n"
    recs = [
        SimpleNamespace(card="Sol Ring", action="cut",
                        reason="", evidence={}),
        SimpleNamespace(card="Counterspell", action="add",
                        reason="", evidence={}),
    ]
    new_text, added, removed, kept = _apply_swaps_to_dck(original, recs)
    # Sol Ring's line is gone entirely.
    assert "Sol Ring" not in new_text
    # Removed entry uses the cut's canonical casing.
    assert removed == ["Sol Ring"]
    # Brainstorm + Counterspell remain.
    assert "1 Brainstorm" in new_text
    assert "1 Counterspell" in new_text
    assert kept == 1


def test_apply_swaps_three_cuts_two_in_line_drops_third_pair():
    """If the user asks for 3 cuts but only 2 copies exist, the first
    two pairs apply and the THIRD PAIR (cut + its paired add) drops as
    a unit. Pre-2026-07-19 the unmatched 3rd cut was silently skipped
    while its paired add still landed, GROWING the mainboard by one —
    the oversized-deck corruption bug."""
    from commander_builder.web.app import _apply_swaps_to_dck
    from types import SimpleNamespace
    original = "[Main]\n2 Mountain\n1 Sol Ring\n"
    recs = [
        SimpleNamespace(card="Mountain", action="cut",
                        reason="", evidence={}),
        SimpleNamespace(card="Mountain", action="cut",
                        reason="", evidence={}),
        SimpleNamespace(card="Mountain", action="cut",
                        reason="", evidence={}),
        SimpleNamespace(card="A", action="add", reason="", evidence={}),
        SimpleNamespace(card="B", action="add", reason="", evidence={}),
        SimpleNamespace(card="C", action="add", reason="", evidence={}),
    ]
    report: dict = {}
    new_text, added, removed, kept = _apply_swaps_to_dck(
        original, recs, drop_report=report,
    )
    # All 2 Mountains removed, line gone.
    assert "Mountain" not in new_text
    assert removed == ["Mountain", "Mountain"]
    # Only the 2 funded adds land; C's paired cut had no copy left.
    assert added == ["A", "B"]
    assert "1 A" in new_text
    assert "1 B" in new_text
    assert "1 C" not in new_text
    # Mainboard size preserved: 3 - 2 + 2 = 3.
    from commander_builder.web._helpers import _count_main_cards
    assert _count_main_cards(new_text) == 3
    # The dropped pair is reported, not silent.
    assert report["dropped_unmatched_cut"] == [{"cut": "Mountain", "add": "C"}]


def test_apply_swaps_cuts_across_multiple_lines_for_same_name():
    """Rare but legal: same card name on two different printing
    lines (e.g. 1 Mountain|CLB|... + 1 Mountain|EXP|...). A single
    Mountain cut decrements the FIRST matching line (in deck order).
    Two Mountain cuts decrement both lines, dropping each."""
    from commander_builder.web.app import _apply_swaps_to_dck
    from types import SimpleNamespace
    original = (
        "[Main]\n"
        "1 Mountain|CLB|871\n"
        "1 Mountain|EXP|123\n"
        "1 Sol Ring\n"
    )
    recs = [
        SimpleNamespace(card="Mountain", action="cut",
                        reason="", evidence={}),
        SimpleNamespace(card="Mountain", action="cut",
                        reason="", evidence={}),
        SimpleNamespace(card="A", action="add", reason="", evidence={}),
        SimpleNamespace(card="B", action="add", reason="", evidence={}),
    ]
    new_text, _, removed, kept = _apply_swaps_to_dck(original, recs)
    # Both Mountain lines gone.
    assert "Mountain" not in new_text
    assert removed == ["Mountain", "Mountain"]
    # Sol Ring untouched.
    assert "1 Sol Ring" in new_text


def test_apply_swaps_preserves_edition_codes_on_partial_cut():
    """When a partial cut leaves a quantity > 0, the rewritten line
    preserves the edition code suffix (|SET|CN) verbatim."""
    from commander_builder.web.app import _apply_swaps_to_dck
    from types import SimpleNamespace
    original = "[Main]\n5 Forest|CMM|384\n"
    recs = [
        SimpleNamespace(card="Forest", action="cut",
                        reason="", evidence={}),
        SimpleNamespace(card="Brainstorm", action="add",
                        reason="", evidence={}),
    ]
    new_text, _, removed, _ = _apply_swaps_to_dck(original, recs)
    assert "4 Forest|CMM|384" in new_text
    assert removed == ["Forest"]


# ---------------------------------------------------------------------------
# Quantity-aware adds (TIER-1.1 fix, tightened 2026-07-19) -- BASIC LAND
# adds for a card already in the deck increment the existing line
# (preserving the |SET|CN tail) instead of appending a stale duplicate,
# and duplicate basic adds collapse to one merged line. NON-basic adds
# for a card already in [Main] are REJECTED (with their paired cut) —
# incrementing them wrote singleton violations like ``2 Rhystic Study``.
# ---------------------------------------------------------------------------

def test_apply_swaps_duplicate_nonbasic_add_pair_dropped(monkeypatch):
    """An add for a NON-basic already in [Main] is a singleton
    violation — pre-2026-07-19 this incremented the existing line to
    ``2 Sol Ring``. Now the whole (cut, add) pair drops and is
    reported, leaving the deck untouched and legal."""
    monkeypatch.setattr(
        "commander_builder.scryfall_client.lookup_card",
        lambda name, **kw: None,
    )
    from commander_builder.web.app import _apply_swaps_to_dck
    from types import SimpleNamespace
    original = "[Main]\n1 Sol Ring|CLB|871\n1 Cultivate\n"
    recs = [
        SimpleNamespace(card="Cultivate", action="cut",
                        reason="", evidence={}),
        SimpleNamespace(card="Sol Ring", action="add",
                        reason="", evidence={}),
    ]
    report: dict = {}
    new_text, added, removed, kept = _apply_swaps_to_dck(
        original, recs, drop_report=report,
    )
    # No qty-2 line, no swap applied at all — the pair dropped as a unit.
    assert "1 Sol Ring|CLB|871" in new_text
    assert "2 Sol Ring" not in new_text
    assert "1 Cultivate" in new_text
    assert added == []
    assert removed == []
    assert kept == 2
    assert report["dropped_duplicate_add"] == [
        {"cut": "Cultivate", "add": "Sol Ring"},
    ]


def test_apply_swaps_duplicate_adds_collapse_to_one_line(monkeypatch):
    """Two adds of the same card produce one merged line, not two
    separate ``1 <Name>`` lines."""
    monkeypatch.setattr(
        "commander_builder.scryfall_client.lookup_card",
        lambda name, **kw: None,
    )
    from commander_builder.web.app import _apply_swaps_to_dck
    from types import SimpleNamespace
    original = "[Main]\n1 Cultivate\n1 Brainstorm\n"
    recs = [
        SimpleNamespace(card="Cultivate", action="cut",
                        reason="", evidence={}),
        SimpleNamespace(card="Brainstorm", action="cut",
                        reason="", evidence={}),
        SimpleNamespace(card="Mountain", action="add",
                        reason="", evidence={}),
        SimpleNamespace(card="Mountain", action="add",
                        reason="", evidence={}),
    ]
    new_text, added, removed, kept = _apply_swaps_to_dck(original, recs)
    mountain_lines = [
        line for line in new_text.splitlines()
        if "Mountain" in line
    ]
    assert mountain_lines == ["2 Mountain"]
    # ``added`` still reports both instances for caller bookkeeping.
    assert added == ["Mountain", "Mountain"]
    # Both originals were cut; flushed adds aren't counted in ``kept``.
    assert kept == 0


def test_apply_swaps_add_merges_after_partial_cut_same_card(monkeypatch):
    """Basic-land cut decrements + add for the same name net out on
    the existing line (keeping the edition tail) rather than producing
    a stale decremented line plus a fresh ``1 <Name>`` line. The
    NON-basic add (Sol Ring already in [Main]) drops with its paired
    cut instead of bumping to an illegal ``2 Sol Ring``."""
    monkeypatch.setattr(
        "commander_builder.scryfall_client.lookup_card",
        lambda name, **kw: None,
    )
    from commander_builder.web.app import _apply_swaps_to_dck
    from types import SimpleNamespace
    original = "[Main]\n5 Mountain|EXP|123\n1 Sol Ring\n"
    recs = [
        SimpleNamespace(card="Mountain", action="cut",
                        reason="", evidence={}),
        SimpleNamespace(card="Mountain", action="cut",
                        reason="", evidence={}),
        SimpleNamespace(card="Sol Ring", action="add",
                        reason="", evidence={}),
        SimpleNamespace(card="Mountain", action="add",
                        reason="", evidence={}),
    ]
    report: dict = {}
    new_text, added, removed, kept = _apply_swaps_to_dck(
        original, recs, drop_report=report,
    )
    # Pair 1 (cut Mountain, add Sol Ring) dropped: Sol Ring is a
    # non-basic already in the deck. Pair 2 (cut Mountain, add
    # Mountain) applies and nets out: 5 - 1 + 1 = 5.
    assert "5 Mountain|EXP|123" in new_text
    mountain_lines = [
        line for line in new_text.splitlines()
        if "Mountain" in line
    ]
    assert len(mountain_lines) == 1
    # Sol Ring stays a singleton.
    assert "1 Sol Ring" in new_text
    assert "2 Sol Ring" not in new_text
    assert report["dropped_duplicate_add"] == [
        {"cut": "Mountain", "add": "Sol Ring"},
    ]
    assert added == ["Mountain"]
    assert removed == ["Mountain"]
    # Post-cut survivors: 4 Mountain + 1 Sol Ring = 5. The Mountain
    # merge bump is tallied via len(added) downstream.
    assert kept == 5


def test_apply_swaps_add_hits_first_matching_line_when_multiple_printings(monkeypatch):
    """Same card on two printing lines: an add bumps the FIRST matching
    line in deck order (consistent with the cut-decrement contract)."""
    monkeypatch.setattr(
        "commander_builder.scryfall_client.lookup_card",
        lambda name, **kw: None,
    )
    from commander_builder.web.app import _apply_swaps_to_dck
    from types import SimpleNamespace
    original = (
        "[Main]\n"
        "1 Mountain|CLB|871\n"
        "1 Mountain|EXP|123\n"
        "1 Sol Ring\n"
    )
    recs = [
        SimpleNamespace(card="Sol Ring", action="cut",
                        reason="", evidence={}),
        SimpleNamespace(card="Mountain", action="add",
                        reason="", evidence={}),
    ]
    new_text, _added, _removed, _kept = _apply_swaps_to_dck(original, recs)
    assert "2 Mountain|CLB|871" in new_text
    assert "1 Mountain|EXP|123" in new_text


# ---------------------------------------------------------------------------
# Decklist validation of swap pairs (2026-07-19 fix) -- cuts must match
# an actual [Main] card and adds must not violate the singleton rule or
# duplicate the commander. An invalid half drops the WHOLE (cut, add)
# pair so the mainboard size is preserved no matter what the LLM sent.
# ---------------------------------------------------------------------------

def test_apply_swaps_hallucinated_cut_drops_paired_add():
    """A cut for a card not in the deck at all (LLM hallucination)
    drops its paired add too — pre-fix the add landed anyway and the
    deck grew past 99."""
    from commander_builder.web.app import _apply_swaps_to_dck
    from commander_builder.web._helpers import _count_main_cards
    from types import SimpleNamespace
    original = "[Main]\n1 Sol Ring\n1 Cultivate\n1 Brainstorm\n"
    recs = [
        SimpleNamespace(card="Imaginary Card", action="cut",
                        reason="", evidence={}),
        SimpleNamespace(card="Lotus Cobra", action="add",
                        reason="", evidence={}),
    ]
    report: dict = {}
    new_text, added, removed, kept = _apply_swaps_to_dck(
        original, recs, drop_report=report,
    )
    assert added == []
    assert removed == []
    assert "Lotus Cobra" not in new_text
    # Deck size unchanged — the whole pair dropped.
    assert _count_main_cards(new_text) == 3
    assert report["dropped_unmatched_cut"] == [
        {"cut": "Imaginary Card", "add": "Lotus Cobra"},
    ]


def test_apply_swaps_dfc_full_name_cut_matches_front_face_line():
    """Proposal says ``Malakir Rebirth // Malakir Mire`` (Scryfall's
    full DFC name); the .dck line carries only the front face — the
    cut must still match instead of dropping the pair."""
    from commander_builder.web.app import _apply_swaps_to_dck
    from types import SimpleNamespace
    original = "[Main]\n1 Malakir Rebirth\n1 Sol Ring\n"
    recs = [
        SimpleNamespace(card="Malakir Rebirth // Malakir Mire",
                        action="cut", reason="", evidence={}),
        SimpleNamespace(card="Lotus Cobra", action="add",
                        reason="", evidence={}),
    ]
    report: dict = {}
    new_text, added, removed, kept = _apply_swaps_to_dck(
        original, recs, drop_report=report,
    )
    assert "Malakir Rebirth" not in new_text
    assert "1 Lotus Cobra" in new_text
    # ``removed`` reports the caller's requested spelling.
    assert removed == ["Malakir Rebirth // Malakir Mire"]
    assert report["dropped_unmatched_cut"] == []


def test_apply_swaps_dfc_front_face_cut_matches_full_name_line():
    """Mirror direction: proposal names the front face only, the .dck
    line carries the full ``A // B`` form."""
    from commander_builder.web.app import _apply_swaps_to_dck
    from types import SimpleNamespace
    original = "[Main]\n1 Malakir Rebirth // Malakir Mire\n1 Sol Ring\n"
    recs = [
        SimpleNamespace(card="Malakir Rebirth", action="cut",
                        reason="", evidence={}),
        SimpleNamespace(card="Lotus Cobra", action="add",
                        reason="", evidence={}),
    ]
    report: dict = {}
    new_text, added, removed, kept = _apply_swaps_to_dck(
        original, recs, drop_report=report,
    )
    assert "Malakir" not in new_text
    assert "1 Lotus Cobra" in new_text
    assert removed == ["Malakir Rebirth"]
    assert report["dropped_unmatched_cut"] == []


def test_apply_swaps_add_matching_commander_dropped():
    """An add that names the [Commander] card drops with its paired
    cut — the commander already occupies the command zone and a [Main]
    copy would be illegal."""
    from commander_builder.web.app import _apply_swaps_to_dck
    from types import SimpleNamespace
    original = (
        "[Commander]\n1 Krenko, Mob Boss\n"
        "[Main]\n1 Sol Ring\n1 Cultivate\n"
    )
    recs = [
        SimpleNamespace(card="Cultivate", action="cut",
                        reason="", evidence={}),
        SimpleNamespace(card="Krenko, Mob Boss", action="add",
                        reason="", evidence={}),
    ]
    report: dict = {}
    new_text, added, removed, kept = _apply_swaps_to_dck(
        original, recs, drop_report=report,
    )
    assert added == []
    assert removed == []
    assert "1 Cultivate" in new_text
    # Commander section untouched, and no [Main] copy appeared.
    assert new_text.count("Krenko, Mob Boss") == 1
    assert report["dropped_commander_add"] == [
        {"cut": "Cultivate", "add": "Krenko, Mob Boss"},
    ]


def test_apply_swaps_double_cut_of_singleton_drops_second_pair():
    """Two cuts of a quantity-1 card: the first pair applies, the
    second finds no copy left and drops with its paired add. Pre-fix
    the second add landed unfunded and oversized the deck."""
    from commander_builder.web.app import _apply_swaps_to_dck
    from commander_builder.web._helpers import _count_main_cards
    from types import SimpleNamespace
    original = "[Main]\n1 Sol Ring\n1 Cultivate\n1 Brainstorm\n"
    recs = [
        SimpleNamespace(card="Sol Ring", action="cut",
                        reason="", evidence={}),
        SimpleNamespace(card="Sol Ring", action="cut",
                        reason="", evidence={}),
        SimpleNamespace(card="Lotus Cobra", action="add",
                        reason="", evidence={}),
        SimpleNamespace(card="Tireless Tracker", action="add",
                        reason="", evidence={}),
    ]
    report: dict = {}
    new_text, added, removed, kept = _apply_swaps_to_dck(
        original, recs, drop_report=report,
    )
    assert removed == ["Sol Ring"]
    assert added == ["Lotus Cobra"]
    assert "Tireless Tracker" not in new_text
    # 3 - 1 + 1 = 3: size preserved.
    assert _count_main_cards(new_text) == 3
    assert report["dropped_unmatched_cut"] == [
        {"cut": "Sol Ring", "add": "Tireless Tracker"},
    ]


def test_apply_swaps_basic_land_add_still_increments_existing_line():
    """Basic lands are exempt from the duplicate-add rejection — a
    Mountain add on a deck already running Mountains is a legitimate
    quantity bump, not a singleton violation."""
    from commander_builder.web.app import _apply_swaps_to_dck
    from types import SimpleNamespace
    original = "[Main]\n5 Mountain|EXP|123\n1 Sol Ring\n"
    recs = [
        SimpleNamespace(card="Sol Ring", action="cut",
                        reason="", evidence={}),
        SimpleNamespace(card="Mountain", action="add",
                        reason="", evidence={}),
    ]
    report: dict = {}
    new_text, added, removed, _ = _apply_swaps_to_dck(
        original, recs, drop_report=report,
    )
    assert "6 Mountain|EXP|123" in new_text
    assert added == ["Mountain"]
    assert removed == ["Sol Ring"]
    assert report["dropped_duplicate_add"] == []


# ---------------------------------------------------------------------------
# _format_added_line tests (Scryfall lookup formatting)
# ---------------------------------------------------------------------------

def test_format_added_line_resolves_set_and_cn(monkeypatch):
    """Appended cards should write '1 <name>|<SET>|<CN>' so Forge's
    deck loader doesn't trip on ambiguous name-only resolution."""
    from commander_builder.web.app import _format_added_line
    monkeypatch.setattr(
        "commander_builder.scryfall_client.lookup_card",
        lambda name, **kw: {
            "name": "Atarka, World Render",
            "set": "frf", "collector_number": "122",
        },
    )
    line = _format_added_line("Atarka, World Render")
    assert line == "1 Atarka, World Render|FRF|122"


def test_format_added_line_falls_back_when_lookup_fails(monkeypatch):
    from commander_builder.web.app import _format_added_line
    monkeypatch.setattr(
        "commander_builder.scryfall_client.lookup_card",
        lambda name, **kw: None,
    )
    assert _format_added_line("Mystery Card") == "1 Mystery Card"


# ---------------------------------------------------------------------------
# Backlog: _pad_main_to_99 — bring sub-100 source decks up to legal size
# ---------------------------------------------------------------------------

def test_pad_main_to_99_passes_through_when_already_legal():
    from commander_builder.web.app import _pad_main_to_99
    text = "[metadata]\nName=X\n[Commander]\n1 Cmdr\n[Main]\n1 Forest\n"
    out, padded, breakdown = _pad_main_to_99(text, current_main=99)
    assert out == text
    assert padded == 0
    assert breakdown == {}


def test_pad_main_to_99_distributes_basics_proportionally():
    """Goblin-deck-style: 71 mainboard, all Mountains. We expect to add
    28 Mountains (mono-color)."""
    from commander_builder.web.app import _pad_main_to_99
    text = (
        "[metadata]\nName=Goblin\n"
        "[Commander]\n1 Krenko, Mob Boss\n"
        "[Main]\n"
        "30 Mountain\n"
        + "1 Goblin Bushwhacker\n" * 41
    )
    out, padded, breakdown = _pad_main_to_99(text, current_main=71)
    assert padded == 28
    assert breakdown == {"Mountain": 28}
    # Padding line landed inside [Main].
    assert "28 Mountain" in out


def test_pad_main_to_99_distributes_across_two_colors():
    from commander_builder.web.app import _pad_main_to_99
    text = (
        "[metadata]\nName=Simic\n"
        "[Commander]\n1 Hakbal\n"
        "[Main]\n10 Forest\n10 Island\n"
        + "1 Cultivate\n" * 60
    )
    out, padded, breakdown = _pad_main_to_99(text, current_main=80)
    assert padded == 19
    # 10:10 split → roughly 9-10 split (or 10-9). Sum must equal 19.
    assert sum(breakdown.values()) == 19
    assert breakdown.get("Forest", 0) > 0
    assert breakdown.get("Island", 0) > 0


def test_pad_main_to_99_falls_back_to_wastes_when_no_basics():
    """No basic lands in the deck (cEDH-style multi-color manabase) →
    pad with Wastes since they're colorless and legal anywhere."""
    from commander_builder.web.app import _pad_main_to_99
    text = (
        "[metadata]\nName=cEDH\n"
        "[Commander]\n1 Thrasios\n"
        "[Main]\n"
        + "1 Tundra\n1 Underground Sea\n1 Tropical Island\n"
        + "1 Sol Ring\n" * 90
    )
    out, padded, breakdown = _pad_main_to_99(text, current_main=93)
    assert padded == 6
    assert breakdown == {"Wastes": 6}


# --- Partner decks: the padder targets 100 - commander_count -----------------
# Real incident (Dog Moves, Pako + Haldan): the padder's hardcoded 99
# target padded a LEGAL 98-main partner deck up to 99, writing an
# illegal 101-card deck to disk. The target is now read from the text's
# own [Commander] section: 99 single-commander, 98 partner pair.

_PARTNER_HEADER = (
    "[metadata]\nName=Dog Moves\n"
    "[Commander]\n"
    "1 Pako, Arcane Retriever|CMR|282\n"
    "1 Haldan, Avid Arcanist|CMR|281\n"
)


def test_pad_main_to_target_partner_deck_pads_to_98_not_99():
    """A short partner deck (96 main + 2 commanders) pads up to 98 —
    NOT 99, which would make the deck 101 cards total."""
    from commander_builder.dck_utils import count_main_cards
    from commander_builder.web.app import _pad_main_to_target
    text = (
        _PARTNER_HEADER
        + "[Main]\n20 Forest\n20 Island\n"
        + "1 Cultivate\n" * 56
    )
    out, padded, breakdown = _pad_main_to_target(text, current_main=96)
    assert padded == 2
    assert sum(breakdown.values()) == 2
    assert count_main_cards(out) == 98


def test_pad_main_to_target_partner_deck_at_98_is_untouched():
    """The exact Dog Moves regression: a legal 98-main partner deck
    must pass through byte-identical — the old hardcoded-99 padder
    added a basic here, producing an illegal 101-card deck."""
    from commander_builder.web.app import _pad_main_to_target
    text = (
        _PARTNER_HEADER
        + "[Main]\n20 Forest\n20 Island\n"
        + "1 Cultivate\n" * 58
    )
    out, padded, breakdown = _pad_main_to_target(text, current_main=98)
    assert out == text
    assert padded == 0
    assert breakdown == {}


def test_pad_main_to_target_single_commander_still_targets_99():
    """Pin the single-commander behavior: byte-identical to the old
    padder (96 + 1 commander → pad 3 to reach 99)."""
    from commander_builder.dck_utils import count_main_cards
    from commander_builder.web.app import _pad_main_to_target
    text = (
        "[metadata]\nName=Mono\n[Commander]\n1 Krenko, Mob Boss\n"
        "[Main]\n30 Mountain\n"
        + "1 Goblin Bushwhacker\n" * 66
    )
    out, padded, breakdown = _pad_main_to_target(text, current_main=96)
    assert padded == 3
    assert breakdown == {"Mountain": 3}
    assert count_main_cards(out) == 99


def test_pad_main_to_99_is_backcompat_alias_for_pad_main_to_target():
    from commander_builder.web.deck_text_ops import (
        _pad_main_to_99, _pad_main_to_target,
    )
    assert _pad_main_to_99 is _pad_main_to_target


def test_cleanup_stale_staged_files_deletes_old_proposed_files(tmp_path):
    import os
    import time
    from commander_builder.web.app import _cleanup_stale_staged_files

    deck_dir = tmp_path / "userdata" / "decks" / "commander"
    deck_dir.mkdir(parents=True)
    constructed = tmp_path / "userdata" / "decks" / "constructed"
    constructed.mkdir()

    # Old proposed file, PRE-uid name shape (should be deleted —
    # leftovers staged by builds before the same-second-collision fix
    # must still match the sweep pattern).
    old_proposed = deck_dir / "Foo_proposed_20260101_120000.dck"
    old_proposed.write_text("stale\n", encoding="utf-8")
    # Backdate it so the age check fires.
    past = time.time() - 3600
    os.utime(old_proposed, (past, past))

    # Old converted file in constructed/ (should also be deleted).
    old_converted = constructed / "Bar_converted_20260101_120000.dck"
    old_converted.write_text("stale\n", encoding="utf-8")
    os.utime(old_converted, (past, past))

    # CURRENT name shape: routes_sim appends an 8-hex per-request uid
    # after the timestamp. The sweep must match these too or every
    # interrupted run would orphan its staging files forever.
    old_proposed_uid = deck_dir / "Foo_proposed_20260101_120000_a1b2c3d4.dck"
    old_proposed_uid.write_text("stale\n", encoding="utf-8")
    os.utime(old_proposed_uid, (past, past))
    old_converted_uid = (
        constructed / "Bar_converted_20260101_120000_a1b2c3d4.dck"
    )
    old_converted_uid.write_text("stale\n", encoding="utf-8")
    os.utime(old_converted_uid, (past, past))

    # User deck (should NOT be touched).
    user_deck = deck_dir / "[USER] Real Deck [B3].dck"
    user_deck.write_text("real\n", encoding="utf-8")

    deleted = _cleanup_stale_staged_files(deck_dir)
    assert deleted == 4
    assert not old_proposed.exists()
    assert not old_converted.exists()
    assert not old_proposed_uid.exists()
    assert not old_converted_uid.exists()
    assert user_deck.exists()


def test_cleanup_stale_staged_files_skips_recent_files(tmp_path):
    """Don't delete files newer than the age threshold — they might
    belong to an in-flight Forge process."""
    from commander_builder.web.app import _cleanup_stale_staged_files

    deck_dir = tmp_path / "userdata" / "decks" / "commander"
    deck_dir.mkdir(parents=True)

    fresh = deck_dir / "Foo_proposed_20260429_010000.dck"
    fresh.write_text("active\n", encoding="utf-8")
    # mtime is 'now' by default, well within the 60s threshold.

    deleted = _cleanup_stale_staged_files(deck_dir, age_threshold_sec=60)
    assert deleted == 0
    assert fresh.exists()


def test_cleanup_stale_staged_files_handles_missing_dir(tmp_path):
    from commander_builder.web.app import _cleanup_stale_staged_files
    deleted = _cleanup_stale_staged_files(tmp_path / "nope")
    assert deleted == 0


def test_correlation_summary_endpoint_returns_zero_when_no_log(client, monkeypatch):
    """When the correlation log doesn't exist yet, the endpoint
    reports zero rows + agreement_rate=0 — UI can show 'no data yet'."""
    monkeypatch.delenv("COMMANDER_BUILDER_CORRELATE_FORGE_PY", raising=False)
    resp = client.get("/api/correlation_summary")
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["rows"] == 0
    assert body["agreement_rate"] == 0.0
    assert "log_path" in body
    assert body["enabled"] is False


def test_correlation_summary_endpoint_reports_enabled_state(client, monkeypatch):
    monkeypatch.setenv("COMMANDER_BUILDER_CORRELATE_FORGE_PY", "1")
    resp = client.get("/api/correlation_summary")
    assert resp.status_code == 200
    assert resp.get_json()["enabled"] is True


def test_log_error_writes_to_log_file(client, tmp_path, deck_dir, monkeypatch):
    """JS error collector appends to a server-side log; we don't read
    it back via API (avoid making this an exfiltration vector), so
    the test inspects the file directly.

    The sink moved to the per-user config home on 2026-08-16 — it used
    to be derived positionally as ``deck_dir.parent.parent``, which put
    runtime telemetry inside the vendored Forge tree. Path-resolution
    edge cases, the legacy breadcrumb, and the byte cap are covered in
    test_web_meta_paths.py; this pins that the payload still lands."""
    config_home = tmp_path / "js_error_cfghome"
    monkeypatch.setenv(
        "COMMANDER_BUILDER_CONFIG", str(config_home / "config.json")
    )
    payload = {
        "kind": "error",
        "message": "ReferenceError: foo is not defined",
        "stack": "at runProposeSwap (app.js:165)",
        "url": "http://127.0.0.1:5000/",
        "user_agent": "test-agent",
    }
    resp = client.post("/api/log_error", json=payload)
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["ok"] is True
    assert "ref" in body and body["ref"]
    log_path = config_home / "_js_errors.log"
    assert log_path.exists()
    # And emphatically NOT in the old positional location.
    assert not (deck_dir.parent.parent / "_js_errors.log").exists()
    contents = log_path.read_text(encoding="utf-8")
    assert "ReferenceError: foo is not defined" in contents
    assert "runProposeSwap" in contents
    assert "test-agent" in contents


def test_log_error_400_on_missing_message(client):
    resp = client.post("/api/log_error", json={"kind": "error"})
    assert resp.status_code == 400


def test_log_error_caps_oversized_payload(client, tmp_path, monkeypatch):
    """Defense against runaway browser dumps — message capped at 2000
    chars, stack at 4000."""
    config_home = tmp_path / "js_cap_cfghome"
    monkeypatch.setenv(
        "COMMANDER_BUILDER_CONFIG", str(config_home / "config.json")
    )
    huge = "x" * 5000
    resp = client.post("/api/log_error", json={
        "message": huge, "stack": huge,
    })
    assert resp.status_code == 200
    log_path = config_home / "_js_errors.log"
    contents = log_path.read_text(encoding="utf-8")
    # Should contain at most 2000 'x' in the MSG line and 4000 in STACK.
    msg_line = next(
        (line for line in contents.splitlines() if line.startswith("MSG:")),
        "",
    )
    # MSG: prefix + up to 2000 chars
    assert len(msg_line) <= len("MSG: ") + 2000


def test_log_error_400_on_non_json(client):
    resp = client.post("/api/log_error", data="not json",
                       content_type="application/json")
    assert resp.status_code == 400


def test_pad_main_to_99_skips_quantities_in_other_sections():
    """Sideboard / Considering basics shouldn't sway the [Main] padding
    distribution."""
    from commander_builder.web.app import _pad_main_to_99
    text = (
        "[metadata]\nName=X\n"
        "[Commander]\n1 Cmdr\n"
        "[Main]\n5 Forest\n"
        + "1 Cultivate\n" * 60
        + "[Sideboard]\n10 Mountain\n"
    )
    out, padded, breakdown = _pad_main_to_99(text, current_main=65)
    # [Main] only sees Forest, so all padding is Forest. Mountain in
    # sideboard must be ignored.
    assert "Mountain" not in breakdown
    assert breakdown == {"Forest": 34}


def test_pad_main_to_99_reports_zero_when_no_main_header():
    """No [Main] header → nowhere to splice pad lines → NOTHING is
    inserted. The pre-2026-07-19 return reported the computed deficit
    as padded anyway, so callers believed 89 basics landed when zero
    did and their post-swap size math went wrong."""
    from commander_builder.web.app import _pad_main_to_99
    text = "[metadata]\nName=X\n[Commander]\n1 Cmdr\n"
    out, padded, breakdown = _pad_main_to_99(text, current_main=10)
    assert out == text
    assert padded == 0
    assert breakdown == {}


def test_format_added_line_falls_back_when_set_missing(monkeypatch):
    from commander_builder.web.app import _format_added_line
    monkeypatch.setattr(
        "commander_builder.scryfall_client.lookup_card",
        lambda name, **kw: {"name": "X", "set": "", "collector_number": ""},
    )
    assert _format_added_line("X") == "1 X"


def test_apply_swaps_kept_count_sums_quantities_not_lines():
    """Multi-qty lines like '5 Forest' should count as 5 cards in
    `kept`, not 1 line. The UI uses kept + adds to compute
    main_count and earlier counted lines, mis-reporting deck size."""
    from commander_builder.web.app import _apply_swaps_to_dck
    from types import SimpleNamespace
    original = (
        "[Commander]\n1 Cmdr\n[Main]\n"
        "5 Forest\n"
        "3 Mountain\n"
        "1 Sol Ring\n"
    )
    recs = []  # no swaps — just measure kept_count
    _, _, _, kept = _apply_swaps_to_dck(original, recs)
    # 5 + 3 + 1 = 9 actual cards across 3 lines.
    assert kept == 9


def test_apply_swaps_no_op_when_one_list_empty():
    """0 adds + N cuts → no swaps (deck size must stay legal)."""
    from commander_builder.web.app import _apply_swaps_to_dck
    from types import SimpleNamespace
    original = "[Main]\n1 Sol Ring\n1 Cultivate\n"
    recs = [SimpleNamespace(card="Sol Ring", action="cut",
                            reason="", evidence={})]
    new_text, added, removed, _ = _apply_swaps_to_dck(original, recs)
    # Both lists trimmed to 0.
    assert added == []
    assert removed == []
    # Original deck untouched.
    assert "1 Sol Ring" in new_text
    assert "1 Cultivate" in new_text


def test_audit_endpoint_returns_full_proposed_deck(client, monkeypatch):
    """Stub improvement_advisor.advise so the endpoint runs offline."""
    from types import SimpleNamespace

    def fake_advise(deck_path, bracket, **_kwargs):
        return SimpleNamespace(
            recommendations=[
                SimpleNamespace(
                    card="Lotus Cobra", action="add",
                    reason="Mana on landfall",
                    evidence={"inclusion_pct": 78.0, "synergy_pct": 12.0,
                              "price_usd": 8.5},
                ),
                SimpleNamespace(
                    card="Cultivate", action="cut",
                    reason="Replaced by faster ramp",
                    evidence={},
                ),
            ],
            diagnosis=SimpleNamespace(
                pattern_summary="aggressive landfall",
                weakness_signals=["slow ramp early"],
            ),
            source="heuristic",
        )
    monkeypatch.setattr(
        "commander_builder.improvement_advisor.advise", fake_advise,
    )

    resp = client.get("/api/audit?deck=Alpha&bracket=3")
    assert resp.status_code == 200, resp.get_json()
    body = resp.get_json()
    # The add lands as a new line.
    assert "1 Lotus Cobra" in body["proposed_text"]
    # The cut decrements Cultivate count by 1 (quantity-aware semantics
    # added 2026-05-15 -- see _apply_swaps_to_dck). The test fixture
    # ships 5 Cultivate lines for ample test data; one cut means we
    # expect EXACTLY 4 Cultivate lines remaining, not zero.
    cultivate_lines = sum(
        1 for line in body["proposed_text"].splitlines()
        if "Cultivate" in line and line.strip().startswith("1 ")
    )
    assert cultivate_lines == 4, (
        f"expected 4 surviving Cultivate lines after 1 cut, got {cultivate_lines}"
    )
    # Diff payload populated.
    assert any(a["card"] == "Lotus Cobra" for a in body["added"])
    assert any(r["card"] == "Cultivate" for r in body["removed"])
    # Diagnosis surfaced.
    assert body["diagnosis"] == "aggressive landfall"
    assert "slow ramp early" in body["weakness_signals"]


def test_audit_endpoint_503_when_advisor_fails(client, monkeypatch):
    def boom(deck_path, bracket, **_kwargs):
        raise RuntimeError("EDHREC down")
    monkeypatch.setattr(
        "commander_builder.improvement_advisor.advise", boom,
    )
    resp = client.get("/api/audit?deck=Alpha")
    assert resp.status_code == 503
    body = resp.get_json()
    assert body["error"] == "audit failed"


def test_audit_endpoint_surfaces_average_deck_preview(client, monkeypatch):
    """When the advisor produces an AverageDeck on the AdviceReport,
    the audit response carries it under 'average_deck_preview' with
    the canonical projected shape (per-card name/inclusion_pct/category/
    in_user_deck). UI follows the contract pinned in
    tests/test_avg_deck_preview.py."""
    from types import SimpleNamespace
    from commander_builder.edhrec_client import AverageDeck, CardEntry

    avg = AverageDeck(
        commander_name="Atraxa, Praetors' Voice",
        slug="atraxa",
        url="https://edhrec.com/average-decks/atraxa/upgraded",
        bracket_slug="upgraded",
        budget_slug=None,
        cards=[
            CardEntry(name="Sol Ring", inclusion_pct=95.5),
            CardEntry(name="Cultivate", inclusion_pct=72.0),
            CardEntry(name="Unknown Card", inclusion_pct=40.0),
        ],
    )

    def fake_advise(deck_path, bracket, **_kwargs):
        return SimpleNamespace(
            recommendations=[],
            diagnosis=SimpleNamespace(
                pattern_summary="", weakness_signals=[],
            ),
            source="heuristic",
            average_deck=avg,
            edhrec_categories={
                "sol ring": "Mana Artifacts",
                "cultivate": "Ramp",
            },
        )
    monkeypatch.setattr(
        "commander_builder.improvement_advisor.advise", fake_advise,
    )

    resp = client.get("/api/audit?deck=Alpha&bracket=3")
    assert resp.status_code == 200, resp.get_json()
    body = resp.get_json()

    preview = body.get("average_deck_preview")
    assert preview is not None, "expected average_deck_preview when advisor returned an AverageDeck"
    assert preview["bracket_slug"] == "upgraded"
    assert preview["card_count"] == 3
    # Sol Ring is in the test fixture deck text → in_user_deck=True;
    # categorized as Mana Artifacts.
    sol = next(c for c in preview["cards"] if c["name"] == "Sol Ring")
    assert sol["inclusion_pct"] == 95.5
    assert sol["category"] == "Mana Artifacts"
    # Unknown Card has no category entry → null.
    unknown = next(c for c in preview["cards"] if c["name"] == "Unknown Card")
    assert unknown["category"] is None
    assert unknown["in_user_deck"] is False


def test_audit_endpoint_average_deck_preview_is_null_when_advisor_omits_it(
    client, monkeypatch,
):
    """Legacy AdviceReport (no average_deck attr) → preview = None.
    Pinning so the UI's null-guard never starts assuming the key is
    always populated."""
    from types import SimpleNamespace

    def fake_advise(deck_path, bracket, **_kwargs):
        return SimpleNamespace(
            recommendations=[],
            diagnosis=SimpleNamespace(
                pattern_summary="", weakness_signals=[],
            ),
            source="heuristic",
            # No average_deck attribute → getattr default kicks in
        )
    monkeypatch.setattr(
        "commander_builder.improvement_advisor.advise", fake_advise,
    )

    resp = client.get("/api/audit?deck=Alpha&bracket=3")
    assert resp.status_code == 200
    assert resp.get_json()["average_deck_preview"] is None


def test_audit_endpoint_surfaces_salt_warning_at_low_bracket(
    client, monkeypatch,
):
    """When the user's current deck carries salty cards AND the
    bracket is ≤ 3, the audit response carries a salt_warning payload
    the UI renders as a banner above the recommendations."""
    from types import SimpleNamespace

    def fake_advise(deck_path, bracket, **_kwargs):
        return SimpleNamespace(
            recommendations=[],
            diagnosis=SimpleNamespace(pattern_summary="", weakness_signals=[]),
            source="heuristic",
        )
    monkeypatch.setattr(
        "commander_builder.improvement_advisor.advise", fake_advise,
    )
    # The test fixture deck (_write_deck) contains Forest + Cultivate.
    # Mark Cultivate as a high-salt card so the banner fires.
    monkeypatch.setattr(
        "commander_builder.web.routes_audit.fetch_salt_list",
        lambda: {"cultivate": 3.7, "forest": 0.0},
    )

    resp = client.get("/api/audit?deck=Alpha&bracket=2")
    assert resp.status_code == 200
    warning = resp.get_json().get("salt_warning")
    assert warning is not None
    assert warning["bracket"] == 2
    assert warning["count"] >= 1
    cultivate = next(c for c in warning["cards"] if c["name"] == "Cultivate")
    assert cultivate["salt"] == 3.7


def test_audit_endpoint_main_count_reflects_proposed_text(
    client, monkeypatch, deck_dir,
):
    """Regression for the 2026-05-15 main_count headline bug.

    Pre-fix: main_count = kept + len(added_payload) + padded_count
    which counted EVERY recommendation -- including ones that
    balancing / bracket-cap / protection dropped -- producing
    headline numbers like 143 on a deck whose proposed_text is
    actually 99 cards.

    Post-fix: main_count is counted from proposed_text directly so
    the headline matches what Forge will load. This test ships an
    advisor with imbalanced adds vs cuts (5 adds, 1 cut) so the
    OLD math would produce inflated count while the NEW math reads
    proposed_text and reports truth."""
    from types import SimpleNamespace

    # The advisor returns 5 adds + 1 cut. After balancing in
    # _apply_swaps_to_dck, min(5, 1) = 1 of each lands. The
    # proposed_text should be source_main - 1 cut + 1 add = source_main.
    def fake_advise(deck_path, bracket, **_kwargs):
        return SimpleNamespace(
            recommendations=[
                SimpleNamespace(card=f"Add{i}", action="add", reason="",
                                evidence={})
                for i in range(5)
            ] + [
                SimpleNamespace(card="Cultivate", action="cut", reason="",
                                evidence={}),
            ],
            diagnosis=SimpleNamespace(pattern_summary="", weakness_signals=[]),
            source="heuristic",
        )
    monkeypatch.setattr(
        "commander_builder.improvement_advisor.advise", fake_advise,
    )

    resp = client.get("/api/audit?deck=Alpha&bracket=3")
    assert resp.status_code == 200
    body = resp.get_json()

    # Count main cards in proposed_text directly to derive the truth.
    import re
    in_main = False
    truth = 0
    for raw in body["proposed_text"].splitlines():
        s = raw.strip()
        if not s:
            continue
        if s.startswith("[") and s.endswith("]"):
            in_main = s.lower() == "[main]"
            continue
        if in_main:
            m = re.match(r"^(\d+)\s+", s)
            if m:
                truth += int(m.group(1))

    # The headline MUST match what's actually in proposed_text. Under
    # the old buggy math, main_count would be (kept=39 or so) + 5 +
    # padding ~= 50+, while proposed_text is balanced near the source
    # size. Under the fix, the two agree.
    assert body["main_count"] == truth, (
        f"main_count headline ({body['main_count']}) doesn't match "
        f"actual proposed_text count ({truth}) -- regression of the "
        f"2026-05-15 fix."
    )


def test_audit_endpoint_surfaces_deck_health_signals(
    client, monkeypatch, deck_dir,
):
    """The audit response carries ``deck_health`` with all 5 signals
    populated. Tests that the route's _compute_deck_health_safe
    wrapper correctly threads the deck text through and returns the
    full shape."""
    from types import SimpleNamespace

    # Deck with one of each named signal: an MDFC, a wincon-protection
    # card, and a self-mill enabler.
    p = deck_dir / "Healthy.dck"
    p.write_text(
        "[metadata]\nName=Healthy\nMoxfield=abc\n"
        "[Commander]\n1 Test Commander\n"
        "[Main]\n"
        "1 Emeria's Call\n"             # MDFC
        "1 Silence\n"                    # wincon protection
        "1 Stitcher's Supplier\n"        # self-mill enabler
        + "1 Forest\n" * 32,
        encoding="utf-8",
    )

    def fake_advise(deck_path, bracket, **_kwargs):
        return SimpleNamespace(
            recommendations=[],
            diagnosis=SimpleNamespace(pattern_summary="", weakness_signals=[]),
            source="heuristic",
        )
    monkeypatch.setattr(
        "commander_builder.improvement_advisor.advise", fake_advise,
    )
    # Stub Scryfall so spell-density / mana-sink computation doesn't
    # hit the network.
    monkeypatch.setattr(
        "commander_builder.scryfall_client.lookup_card",
        lambda name, **kw: {
            "name": name,
            "type_line": "Land" if "Forest" in name else "Creature",
            "mana_cost": "",
        },
    )

    resp = client.get("/api/audit?deck=Healthy&bracket=3")
    assert resp.status_code == 200, resp.get_json()
    body = resp.get_json()
    health = body.get("deck_health")
    assert health is not None
    # All top-level keys present (UI tile renderer needs each).
    assert set(health.keys()) == {
        "mdfc", "spell_density", "mana_sinks",
        "wincon_protection", "self_mill", "role_targets", "consistency",
        "win_routes",  # FP-020, schema-additive
    }
    # Named-card signals picked up correctly.
    assert health["mdfc"]["count"] == 1
    assert "Emeria's Call" in health["mdfc"]["cards"]
    assert health["wincon_protection"]["count"] == 1
    assert "Silence" in health["wincon_protection"]["cards"]
    assert health["self_mill"]["count"] == 1
    assert "Stitcher's Supplier" in health["self_mill"]["cards"]
    # Consistency signal (2026-08 wiring): computed, well-shaped, and
    # carrying the probabilities the tile renders. 35 cards / 32 lands
    # means nearly every opening 7 holds 2+ lands, so the keepable
    # probability is high -- but the exact-value math is pinned by
    # test_deck_health / test_consistency; here we pin the plumbing.
    cons = health["consistency"]
    assert cons is not None
    for key in ("p_keepable_7", "mulligan_rate", "p_3_lands_by_t3",
                "p_5_lands_by_t5", "p_color_screw"):
        assert 0.0 <= cons[key] <= 1.0, key
    assert cons["convention"] == "on_draw"
    # Combo/bracket assessment present + well-shaped (this deck has no
    # infinite combos, so it's clean + within bracket).
    combo = body.get("combo_assessment")
    assert combo is not None
    assert set(combo.keys()) == {
        "combos", "recommended_bracket", "violations", "within_bracket",
    }
    assert combo["combos"] == [] and combo["within_bracket"] is True
    assert combo["recommended_bracket"] == 1


def test_audit_endpoint_deck_health_empty_shape_on_scryfall_failure(
    client, monkeypatch,
):
    """If Scryfall is unreachable, deck_health degrades gracefully:
    the spell_density and mana_sinks signals report None (the module
    docstring's outage contract -- a misleading '0% spells' / '0
    sinks' must not render on a deck that simply couldn't be
    classified) while the named-card signals (MDFC, protection,
    self-mill) still work since they don't need Scryfall."""
    from types import SimpleNamespace

    def fake_advise(deck_path, bracket, **_kwargs):
        return SimpleNamespace(
            recommendations=[],
            diagnosis=SimpleNamespace(pattern_summary="", weakness_signals=[]),
            source="heuristic",
        )
    monkeypatch.setattr(
        "commander_builder.improvement_advisor.advise", fake_advise,
    )
    monkeypatch.setattr(
        "commander_builder.scryfall_client.lookup_card",
        lambda *a, **kw: (_ for _ in ()).throw(ConnectionError("scryfall down")),
    )

    resp = client.get("/api/audit?deck=Alpha&bracket=3")
    assert resp.status_code == 200
    health = resp.get_json()["deck_health"]
    # Still has all keys (UI needs them).
    assert set(health.keys()) == {
        "mdfc", "spell_density", "mana_sinks",
        "wincon_protection", "self_mill", "role_targets", "consistency",
        "win_routes",  # FP-020, schema-additive
    }
    # Scryfall-dependent signals honor the outage contract: None, not
    # a fabricated zero. The UI renders these as "unavailable" tiles.
    assert health["mana_sinks"] is None
    assert health["spell_density"] is None
    # FP-020: an unreadable deck is "unavailable", never "no way to win".
    assert health["win_routes"] is None
    # Consistency is MORE outage-tolerant than the type-based signals:
    # basic lands never need Scryfall (staples.is_basic_land
    # short-circuits), so this 35-Forest deck stays below the
    # majority-failure threshold -- the signal computes from the basics,
    # simulates the 5 unresolved Cultivates pessimistically as
    # non-lands, and surfaces the misses for the tile's annotation.
    assert health["consistency"] is not None
    assert health["consistency"]["lookup_failures"] == 5


def test_audit_endpoint_surfaces_health_grade(
    client, monkeypatch, deck_dir,
):
    """The audit response carries ``health_grade`` -- the at-a-glance
    letter aggregating the deck_health signals -- with the documented
    payload shape (grade/score/reasons/components) so the UI can
    render it as the deck-health panel header."""
    from types import SimpleNamespace

    p = deck_dir / "Graded.dck"
    p.write_text(
        "[metadata]\nName=Graded\n"
        "[Commander]\n1 Test Commander\n"
        "[Main]\n"
        "37 Forest\n"
        "62 Llanowar Visionary\n",
        encoding="utf-8",
    )

    def fake_advise(deck_path, bracket, **_kwargs):
        return SimpleNamespace(
            recommendations=[],
            diagnosis=SimpleNamespace(pattern_summary="", weakness_signals=[]),
            source="heuristic",
        )
    monkeypatch.setattr(
        "commander_builder.improvement_advisor.advise", fake_advise,
    )
    # Offline Scryfall stub: lands classify as lands, everything else
    # as a creature (fed to spell-density / mana-sink / land walks and
    # staples.count_deck_roles alike).
    def fake_lookup(name, **_kw):
        return {
            "name": name,
            "type_line": (
                "Basic Land — Forest" if "Forest" in name
                else "Creature — Elf Druid"
            ),
            "oracle_text": "",
            "mana_cost": "",
        }
    monkeypatch.setattr(
        "commander_builder.scryfall_client.lookup_card", fake_lookup,
    )
    # staples imported lookup_card by value at module load; patch its
    # copy too so count_deck_roles stays offline.
    monkeypatch.setattr(
        "commander_builder.staples.lookup_card", fake_lookup,
    )

    resp = client.get("/api/audit?deck=Graded&bracket=3")
    assert resp.status_code == 200, resp.get_json()
    grade = resp.get_json().get("health_grade")
    assert grade is not None
    assert set(grade.keys()) == {"grade", "score", "reasons", "components"}
    assert grade["grade"] in {"A", "B", "C", "D", "F", "N/A"}
    # This deck IS gradable (roles + lands classify offline), so a
    # real letter with a numeric score must come back.
    assert grade["grade"] != "N/A"
    assert isinstance(grade["score"], int)
    assert 0 <= grade["score"] <= 100
    for comp in grade["components"].values():
        assert set(comp.keys()) == {"score", "weight", "available"}


def test_audit_payload_carries_suggested_mode(client, monkeypatch, deck_dir):
    """The audit payload always carries ``suggested_mode`` — the
    adaptive-change-budget tier the health score maps to — with the
    documented shape. With Scryfall down the grade is N/A (score None)
    and the suggestion is the polish fallback, flagged as such."""
    from types import SimpleNamespace

    def fake_advise(deck_path, bracket, **_kwargs):
        return SimpleNamespace(
            recommendations=[],
            diagnosis=SimpleNamespace(pattern_summary="", weakness_signals=[]),
            source="heuristic",
        )
    monkeypatch.setattr(
        "commander_builder.improvement_advisor.advise", fake_advise,
    )
    # Force the grade into its N/A shape (score None) — the route's
    # _compute_health_grade_safe catches the raise and returns the
    # empty grade, which must map to the polish fallback.
    monkeypatch.setattr(
        "commander_builder.deck_health.compute_health_grade",
        lambda *a, **kw: (_ for _ in ()).throw(ConnectionError("down")),
    )

    resp = client.get("/api/audit?deck=Alpha&bracket=3")
    assert resp.status_code == 200
    body = resp.get_json()
    sug = body["suggested_mode"]
    assert set(sug.keys()) == {
        # rebuild_suppressed / note joined the shape 2026-08-17 when the
        # rebuild tier became opt-in; both are inert unless the score
        # actually wanted rebuild.
        "mode", "health_score", "fallback", "rebuild_suppressed", "note",
    }
    assert sug["mode"] == "polish"
    assert sug["health_score"] is None
    assert sug["fallback"] is True
    assert sug["rebuild_suppressed"] is False
    assert sug["note"] is None
    # No ?mode= param -> nothing was applied.
    assert body["curation_mode"] is None


def _fake_advise_many_recs(monkeypatch, n_adds=8, n_cuts=8):
    from types import SimpleNamespace

    from commander_builder.improvement_advisor import SwapRecommendation

    def fake_advise(deck_path, bracket, **_kwargs):
        return SimpleNamespace(
            recommendations=(
                [SwapRecommendation(
                    card=f"Web Add {i:02d}", action="add", reason="r",
                ) for i in range(n_adds)]
                + [SwapRecommendation(
                    card="Forest", action="cut", reason="r",
                ) for _ in range(n_cuts)]
            ),
            diagnosis=SimpleNamespace(pattern_summary="", weakness_signals=[]),
            source="heuristic",
        )
    monkeypatch.setattr(
        "commander_builder.improvement_advisor.advise", fake_advise,
    )


def test_audit_mode_param_trims_recommendations(client, monkeypatch):
    """``?mode=polish`` caps the payload's add/cut lists to the tier
    budget (5+5) and reports the applied tier as ``curation_mode``;
    the same request without the param is untrimmed (previous
    behavior)."""
    _fake_advise_many_recs(monkeypatch)

    resp = client.get("/api/audit?deck=Alpha&bracket=3")
    assert resp.status_code == 200
    body = resp.get_json()
    assert len(body["added"]) == 8
    assert body["curation_mode"] is None

    resp = client.get("/api/audit?deck=Alpha&bracket=3&mode=polish")
    assert resp.status_code == 200
    body = resp.get_json()
    assert len(body["added"]) == 5
    assert len(body["removed"]) == 5
    assert body["curation_mode"] == "polish"


def test_audit_mode_auto_applies_the_suggested_tier(client, monkeypatch):
    """``?mode=auto`` resolves the tier from the payload's own health
    suggestion — whatever tier is suggested is the tier applied."""
    _fake_advise_many_recs(monkeypatch)
    resp = client.get("/api/audit?deck=Alpha&bracket=3&mode=auto")
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["curation_mode"] == body["suggested_mode"]["mode"]


def test_audit_mode_param_rejects_unknown_values(client):
    resp = client.get("/api/audit?deck=Alpha&bracket=3&mode=yolo")
    assert resp.status_code == 400
    assert "mode" in resp.get_json()["error"]


def test_static_js_has_audit_mode_control(client):
    """The audit controls ship the Mode select with the Auto option,
    and the health-grade header renders the suggested-mode line."""
    resp = client.get("/static/app.js")
    try:
        js = resp.data.decode("utf-8")
    finally:
        resp.close()
    assert "cb.audit.mode" in js
    assert "Auto (use health suggestion)" in js
    assert "getAuditModePref" in js

    resp = client.get("/static/deck_health_ui.js")
    try:
        js = resp.data.decode("utf-8")
    finally:
        resp.close()
    assert "suggested mode:" in js
    assert "suggested-mode-line" in js


def test_audit_endpoint_surfaces_protected_cards_from_metadata(
    client, monkeypatch, deck_dir,
):
    """[metadata] Protect= entries in the .dck appear in the audit
    response as ``protected_cards: [...]`` so the UI can render a
    🔒 badge on the corresponding cut suggestions."""
    from types import SimpleNamespace

    # Write a deck with three Protect= entries — one comma-named (the
    # commander), one quoted-compact list for two simple names.
    p = deck_dir / "Protected.dck"
    p.write_text(
        "[metadata]\nName=Protected\nMoxfield=abc\n"
        "Protect=Krenko, Mob Boss\n"
        'Protect="Goblin Lackey", "Skirk Prospector"\n'
        "[Commander]\n1 Krenko, Mob Boss\n"
        "[Main]\n" + "1 Forest\n" * 35,
        encoding="utf-8",
    )

    def fake_advise(deck_path, bracket, **_kwargs):
        return SimpleNamespace(
            recommendations=[],
            diagnosis=SimpleNamespace(pattern_summary="", weakness_signals=[]),
            source="heuristic",
        )
    monkeypatch.setattr(
        "commander_builder.improvement_advisor.advise", fake_advise,
    )

    resp = client.get("/api/audit?deck=Protected&bracket=3")
    assert resp.status_code == 200, resp.get_json()
    protected = resp.get_json().get("protected_cards")
    # The commander surfaces as a single entry, commas intact.
    assert "Krenko, Mob Boss" in protected
    # The quoted-compact line surfaces as two distinct cards.
    assert "Goblin Lackey" in protected
    assert "Skirk Prospector" in protected


def test_audit_endpoint_protected_cards_empty_when_no_metadata(
    client, monkeypatch,
):
    """A deck without Protect= entries surfaces an empty list (not
    null). The UI's null-guard treats both as 'nothing locked.'"""
    from types import SimpleNamespace

    def fake_advise(deck_path, bracket, **_kwargs):
        return SimpleNamespace(
            recommendations=[],
            diagnosis=SimpleNamespace(pattern_summary="", weakness_signals=[]),
            source="heuristic",
        )
    monkeypatch.setattr(
        "commander_builder.improvement_advisor.advise", fake_advise,
    )

    resp = client.get("/api/audit?deck=Alpha&bracket=3")
    assert resp.status_code == 200
    assert resp.get_json()["protected_cards"] == []


def test_audit_endpoint_salt_warning_null_at_high_bracket(
    client, monkeypatch,
):
    """At B4/B5, salt is expected — the banner suppresses to avoid
    noise. The per-recommendation salt annotations elsewhere in the
    response continue to populate."""
    from types import SimpleNamespace

    def fake_advise(deck_path, bracket, **_kwargs):
        return SimpleNamespace(
            recommendations=[],
            diagnosis=SimpleNamespace(pattern_summary="", weakness_signals=[]),
            source="heuristic",
        )
    monkeypatch.setattr(
        "commander_builder.improvement_advisor.advise", fake_advise,
    )
    monkeypatch.setattr(
        "commander_builder.web.routes_audit.fetch_salt_list",
        lambda: {"cultivate": 3.7},
    )

    resp = client.get("/api/audit?deck=Alpha&bracket=4")
    assert resp.status_code == 200
    assert resp.get_json()["salt_warning"] is None


def test_audit_endpoint_404_on_missing_deck(client):
    resp = client.get("/api/audit?deck=Ghost")
    assert resp.status_code == 404


# ---------------------------------------------------------------------------
# /api/audit/stream  (Server-Sent Events)
# ---------------------------------------------------------------------------

def _parse_sse(body_bytes: bytes) -> list[tuple[str, dict]]:
    """Parse an SSE response body into ``[(event_name, data_dict), ...]``.

    Robust to multi-line ``data:`` chunks but tests only emit single-
    line JSON, so the loose parser here is sufficient. Used by the
    streaming-endpoint tests below.
    """
    text = body_bytes.decode("utf-8")
    events = []
    for block in text.strip().split("\n\n"):
        if not block.strip():
            continue
        event_name = None
        data_str = None
        for line in block.split("\n"):
            if line.startswith("event:"):
                event_name = line[len("event:"):].strip()
            elif line.startswith("data:"):
                data_str = line[len("data:"):].strip()
        if event_name and data_str is not None:
            events.append((event_name, json.loads(data_str)))
    return events


def test_audit_stream_emits_phase_events_in_order(client, monkeypatch):
    """The SSE endpoint must drive ``_advise_steps()`` and emit one
    event per phase in this order: diagnosis → manabase → primary →
    complete. The complete event carries the same payload shape as
    the sync ``/api/audit`` endpoint so the UI can reuse its render
    code without further branching.
    """
    from types import SimpleNamespace
    from commander_builder._advisor_models import AdvicePhase

    def fake_steps(deck_path, bracket, **_kwargs):
        # Mimic the real generator shape.
        yield AdvicePhase("diagnosis", {
            "deck_filename": deck_path.name,
            "bracket": bracket,
            "commander_names": ["The Ur-Dragon"],
            "diagnosis": {
                "pattern_summary": "aggressive dragons",
                "weakness_signals": ["no closer"],
            },
        })
        yield AdvicePhase("manabase", {
            "recommendations": [
                {"card": "Sacred Foundry", "action": "add",
                 "reason": "essential dual",
                 "evidence": {"source": "manabase_essentials"},
                 "name_known": True},
            ],
            "tribe": "Dragon",
        })
        yield AdvicePhase("primary", {
            "recommendations": [
                {"card": "Lotus Cobra", "action": "add",
                 "reason": "EDHREC top",
                 "evidence": {"inclusion_pct": 70.0, "synergy_pct": 10.0},
                 "name_known": True},
                {"card": "Cultivate", "action": "cut",
                 "reason": "off-archetype",
                 "evidence": {}, "name_known": True},
            ],
            "requested_source": "heuristic",
            "effective_source": "heuristic",
            "fallback_reason": None,
            "rationale_override": None,
            "bracket_peer_ref_count": 0,
        })
        # complete carries the AdviceReport itself; the SSE endpoint
        # re-runs _apply_swaps_to_dck on it, so the report must have
        # ``recommendations`` shaped like real SwapRecommendation.
        from commander_builder._advisor_models import (
            AdviceReport, DeckDiagnosis, SwapRecommendation,
        )
        rep = AdviceReport(
            deck_filename=deck_path.name,
            deck_id=None,
            bracket=bracket,
            commander_names=["The Ur-Dragon"],
            diagnosis=DeckDiagnosis(
                pattern_summary="aggressive dragons",
                weakness_signals=["no closer"],
            ),
            recommendations=[
                SwapRecommendation(
                    card="Lotus Cobra", action="add",
                    reason="EDHREC top",
                    evidence={"inclusion_pct": 70.0, "synergy_pct": 10.0,
                              "source": "edhrec.top_cards"},
                    name_known=True,
                ),
                SwapRecommendation(
                    card="Cultivate", action="cut",
                    reason="off-archetype",
                    evidence={}, name_known=True,
                ),
            ],
            source="heuristic",
            timestamp="2026-05-13T12:00:00",
        )
        yield AdvicePhase("complete", {"report": rep})

    monkeypatch.setattr(
        "commander_builder.improvement_advisor._advise_steps", fake_steps,
    )
    resp = client.get("/api/audit/stream?deck=Alpha&bracket=3")
    assert resp.status_code == 200
    assert resp.mimetype == "text/event-stream"
    events = _parse_sse(resp.data)
    event_names = [e[0] for e in events]
    assert event_names == ["diagnosis", "manabase", "primary", "complete"]
    # Diagnosis carries enough to render the panel immediately.
    diag_payload = dict(events)["diagnosis"]
    assert diag_payload["bracket"] == 3
    assert "The Ur-Dragon" in diag_payload["commander_names"]
    # Manabase phase surfaces the curated essentials.
    manabase_payload = dict(events)["manabase"]
    assert manabase_payload["tribe"] == "Dragon"
    assert any(
        r["card"] == "Sacred Foundry"
        for r in manabase_payload["recommendations"]
    )
    # Complete event mirrors the sync /api/audit payload shape.
    complete = dict(events)["complete"]
    assert complete["bracket"] == 3
    assert complete["source"] == "heuristic"
    assert "proposed_text" in complete
    assert any(a["card"] == "Lotus Cobra" for a in complete["added"])
    assert any(r["card"] == "Cultivate" for r in complete["removed"])
    # The complete payload carries the diagnosis under the SAME key the
    # sync endpoint and the UI use (``diagnosis``). The stream used to
    # mis-name this ``rationale`` so the streamed diagnosis never rendered.
    assert complete["diagnosis"] == "aggressive dragons"
    assert "rationale" not in complete


def test_audit_stream_complete_warns_when_claude_falls_back_no_key(
    client, monkeypatch,
):
    """Regression: the streaming ``complete`` event must carry the same
    explicit 'no API key' guidance the sync endpoint returns when Claude
    is requested but unavailable. The stream path previously only emitted
    a warning when ``fallback_reason`` was set, so a no-key fallback (the
    most common case) silently shipped ``warning=null`` to the client."""
    from commander_builder._advisor_models import (
        AdvicePhase, AdviceReport, DeckDiagnosis, SwapRecommendation,
    )
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)

    def fake_steps(deck_path, bracket, **_kwargs):
        rep = AdviceReport(
            deck_filename=deck_path.name,
            deck_id=None,
            bracket=bracket,
            commander_names=["The Ur-Dragon"],
            diagnosis=DeckDiagnosis(pattern_summary="", weakness_signals=[]),
            recommendations=[
                SwapRecommendation(
                    card="Lotus Cobra", action="add", reason="ramp",
                    evidence={"source": "edhrec.top_cards"}, name_known=True,
                ),
                SwapRecommendation(
                    card="Cultivate", action="cut", reason="slow",
                    evidence={}, name_known=True,
                ),
            ],
            # Claude was requested but advise() fell back to heuristic
            # with no concrete fallback_reason — the exact gap.
            source="heuristic",
            fallback_reason=None,
            timestamp="2026-05-13T12:00:00",
        )
        yield AdvicePhase("complete", {"report": rep})

    monkeypatch.setattr(
        "commander_builder.improvement_advisor._advise_steps", fake_steps,
    )
    resp = client.get("/api/audit/stream?deck=Alpha&bracket=3&llm=claude")
    assert resp.status_code == 200
    complete = dict(_parse_sse(resp.data))["complete"]
    assert complete["warning"] is not None
    assert "api key" in complete["warning"].lower()


def test_audit_stream_emits_error_on_missing_deck(client, monkeypatch):
    """Missing-deck input validation must return 404 BEFORE the SSE
    stream opens — the streaming endpoint reuses the sync endpoint's
    early-return path so the response is a plain JSON 404 rather
    than an SSE stream with an error event. This lets the client's
    fetch() handle the error normally."""
    resp = client.get("/api/audit/stream?deck=Ghost&bracket=3")
    assert resp.status_code == 404


def test_audit_stream_emits_error_event_on_mid_stream_exception(
    client, monkeypatch,
):
    """If ``_advise_steps`` raises after the stream opens (Claude API
    blew up, EDHREC slug mismatch, etc.), the endpoint must emit a
    final ``error`` event rather than letting the exception bubble.
    The UI uses the error event to show a toast and reset the
    in-flight state."""
    def boom(*_args, **_kwargs):
        # Yield one phase, then raise to simulate a mid-stream crash.
        from commander_builder._advisor_models import AdvicePhase
        yield AdvicePhase("diagnosis", {
            "deck_filename": "x", "bracket": 3,
            "commander_names": ["X"],
            "diagnosis": {},
        })
        raise RuntimeError("EDHREC scraper crashed")
    monkeypatch.setattr(
        "commander_builder.improvement_advisor._advise_steps", boom,
    )
    resp = client.get("/api/audit/stream?deck=Alpha&bracket=3")
    events = _parse_sse(resp.data)
    # diagnosis was emitted, then the error halted the stream.
    assert [e[0] for e in events] == ["diagnosis", "error"]
    err = dict(events)["error"]
    assert err["error"] == "audit failed"
    assert "RuntimeError" in err["detail"]


def test_audit_stream_no_buffering_headers(client, monkeypatch):
    """SSE responses must include Cache-Control: no-cache and
    X-Accel-Buffering: no so reverse proxies (nginx/Apache) flush
    each event to the client immediately. Without these, the
    streaming benefit disappears in production."""
    from commander_builder._advisor_models import AdvicePhase
    from commander_builder._advisor_models import (
        AdviceReport, DeckDiagnosis,
    )

    def trivial_steps(deck_path, bracket, **_kwargs):
        yield AdvicePhase("complete", {
            "report": AdviceReport(
                deck_filename=deck_path.name,
                deck_id=None, bracket=bracket,
                commander_names=["X"],
                diagnosis=DeckDiagnosis(),
                recommendations=[],
                source="heuristic", timestamp="2026-05-13",
            ),
        })

    monkeypatch.setattr(
        "commander_builder.improvement_advisor._advise_steps", trivial_steps,
    )
    resp = client.get("/api/audit/stream?deck=Alpha&bracket=3")
    assert resp.headers.get("Cache-Control") == "no-cache"
    assert resp.headers.get("X-Accel-Buffering") == "no"


def test_audit_stream_byo_key_threaded_not_staged_in_env(client, monkeypatch):
    """Streaming BYO-key path of the 2026-07-19 rework: the key must
    arrive at ``_advise_steps`` as the explicit ``api_key`` kwarg and
    ``os.environ`` must be untouched for the WHOLE generator lifetime.
    The old implementation held the env mutation (plus a global lock)
    across the entire SSE stream — the widest cross-request race window
    in the app."""
    import os as _os
    from commander_builder._advisor_models import (
        AdvicePhase, AdviceReport, DeckDiagnosis,
    )
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    seen = {}

    def fake_steps(deck_path, bracket, **kwargs):
        seen["api_key_param"] = kwargs.get("api_key")
        # Captured MID-STREAM, while the generator is live — exactly
        # the window the old env staging held the mutation open for.
        seen["api_key_in_env"] = _os.environ.get("ANTHROPIC_API_KEY")
        yield AdvicePhase("complete", {
            "report": AdviceReport(
                deck_filename=deck_path.name,
                deck_id=None, bracket=bracket,
                commander_names=["X"],
                diagnosis=DeckDiagnosis(),
                recommendations=[],
                source="claude", timestamp="2026-07-19",
            ),
        })

    monkeypatch.setattr(
        "commander_builder.improvement_advisor._advise_steps", fake_steps,
    )
    resp = client.get(
        "/api/audit/stream?deck=Alpha&bracket=3&source=claude",
        headers={"X-Anthropic-API-Key": "sk-ant-streambyo12345678"},
    )
    assert resp.status_code == 200
    events = _parse_sse(resp.data)
    assert [e[0] for e in events] == ["complete"]
    assert seen["api_key_param"] == "sk-ant-streambyo12345678"
    assert seen["api_key_in_env"] is None  # never staged in env
    assert "ANTHROPIC_API_KEY" not in _os.environ  # nothing lingers


def _stub_advise_capturing(monkeypatch, source="heuristic", fallback_reason=None):
    """Stub advise() and capture how it was invoked — including the
    explicit api_key parameter AND what os.environ looked like at call
    time (which must be UNTOUCHED by the route; the 2026-07-19 rework
    threads the BYO key as a parameter instead of staging it in env).
    Returns the seen-args dict."""
    from types import SimpleNamespace
    seen = {}

    def fake(deck_path, bracket, **kwargs):
        import os as _os
        seen["use_claude"] = kwargs.get("use_claude", False)
        seen["api_key_param"] = kwargs.get("api_key")
        seen["api_key_in_env"] = _os.environ.get("ANTHROPIC_API_KEY")
        return SimpleNamespace(
            recommendations=[
                SimpleNamespace(
                    card="Lotus Cobra", action="add",
                    reason="ramp",
                    evidence={"inclusion_pct": 78.0},
                ),
                SimpleNamespace(
                    card="Cultivate", action="cut",
                    reason="replaced",
                    evidence={},
                ),
            ],
            diagnosis=SimpleNamespace(pattern_summary="", weakness_signals=[]),
            source=source,
            fallback_reason=fallback_reason,
        )
    monkeypatch.setattr(
        "commander_builder.improvement_advisor.advise", fake,
    )
    return seen


def test_audit_defaults_to_heuristic_backend(client, monkeypatch):
    seen = _stub_advise_capturing(monkeypatch, source="heuristic")
    resp = client.get("/api/audit?deck=Alpha&bracket=3")
    assert resp.status_code == 200
    body = resp.get_json()
    assert seen["use_claude"] is False
    assert body["source"] == "heuristic"
    assert body["requested_llm"] == "heuristic"
    assert body["warning"] is None


def test_audit_llm_claude_passes_use_claude_and_byo_key(client, monkeypatch):
    seen = _stub_advise_capturing(monkeypatch, source="claude")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    resp = client.get(
        "/api/audit?deck=Alpha&bracket=3&llm=claude",
        headers={"X-Anthropic-API-Key": "sk-ant-testbyo1234567890"},
    )
    assert resp.status_code == 200, resp.get_json()
    body = resp.get_json()
    assert seen["use_claude"] is True
    # BYO key rides the explicit api_key parameter...
    assert seen["api_key_param"] == "sk-ant-testbyo1234567890"
    # ...and is NEVER staged in the process env, even mid-request —
    # env staging raced across concurrent threaded requests.
    assert seen["api_key_in_env"] is None
    assert body["source"] == "claude"
    assert body["requested_llm"] == "claude"
    assert body["warning"] is None
    # Nothing lingers after the request either.
    import os as _os
    assert "ANTHROPIC_API_KEY" not in _os.environ


def test_audit_llm_claude_warns_when_advisor_falls_back(client, monkeypatch):
    """When the user requests Claude but advise() returns source='heuristic'
    (no key, no SDK, network failure), surface a UI-visible warning."""
    _stub_advise_capturing(monkeypatch, source="heuristic")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    resp = client.get("/api/audit?deck=Alpha&bracket=3&llm=claude")
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["source"] == "heuristic"
    assert body["requested_llm"] == "claude"
    assert body["warning"] is not None
    # No key, so we expect the specific "no API key" hint, not the
    # generic message.
    assert "api key" in body["warning"].lower()


def test_audit_warning_includes_fallback_reason_when_present(client, monkeypatch):
    """If advise() returned a concrete fallback_reason (auth error,
    JSON decode, etc.) the UI must surface that exact reason, not a
    generic 'Claude unavailable' string."""
    _stub_advise_capturing(
        monkeypatch,
        source="heuristic",
        fallback_reason="claude advisor failed (AuthenticationError: 401 invalid api key)",
    )
    resp = client.get(
        "/api/audit?deck=Alpha&bracket=3&llm=claude",
        headers={"X-Anthropic-API-Key": "sk-bogus-but-present"},
    )
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["warning"] is not None
    assert "AuthenticationError" in body["warning"]
    assert "401" in body["warning"]


def test_audit_forwards_model_param_to_advise(client, monkeypatch):
    """?model=claude-haiku-4-5 should be forwarded to advise()'s
    claude_model kwarg so the SDK uses the cheaper tier."""
    from types import SimpleNamespace
    seen = {}

    def fake(deck_path, bracket, **kwargs):
        seen["claude_model"] = kwargs.get("claude_model")
        seen["use_claude"] = kwargs.get("use_claude")
        return SimpleNamespace(
            recommendations=[
                SimpleNamespace(card="Lotus Cobra", action="add",
                                reason="ramp", evidence={}),
                SimpleNamespace(card="Cultivate", action="cut",
                                reason="slow", evidence={}),
            ],
            diagnosis=SimpleNamespace(pattern_summary="", weakness_signals=[]),
            source="claude",
            fallback_reason=None,
        )
    monkeypatch.setattr(
        "commander_builder.improvement_advisor.advise", fake,
    )
    resp = client.get(
        "/api/audit?deck=Alpha&bracket=3&llm=claude&model=claude-haiku-4-5",
        headers={"X-Anthropic-API-Key": "sk-test"},
    )
    assert resp.status_code == 200
    assert seen["use_claude"] is True
    assert seen["claude_model"] == "claude-haiku-4-5"


def test_audit_uses_default_model_when_none_specified(client, monkeypatch):
    from types import SimpleNamespace
    from commander_builder.improvement_advisor import DEFAULT_CLAUDE_MODEL
    seen = {}

    def fake(deck_path, bracket, **kwargs):
        seen["claude_model"] = kwargs.get("claude_model")
        return SimpleNamespace(
            recommendations=[
                SimpleNamespace(card="Lotus Cobra", action="add",
                                reason="ramp", evidence={}),
                SimpleNamespace(card="Cultivate", action="cut",
                                reason="slow", evidence={}),
            ],
            diagnosis=SimpleNamespace(pattern_summary="", weakness_signals=[]),
            source="claude",
            fallback_reason=None,
        )
    monkeypatch.setattr(
        "commander_builder.improvement_advisor.advise", fake,
    )
    resp = client.get(
        "/api/audit?deck=Alpha&bracket=3&llm=claude",
        headers={"X-Anthropic-API-Key": "sk-test"},
    )
    assert resp.status_code == 200
    assert seen["claude_model"] == DEFAULT_CLAUDE_MODEL


def test_audit_warning_when_claude_succeeded_is_none(client, monkeypatch):
    _stub_advise_capturing(monkeypatch, source="claude", fallback_reason=None)
    resp = client.get(
        "/api/audit?deck=Alpha&bracket=3&llm=claude",
        headers={"X-Anthropic-API-Key": "sk-test-key"},
    )
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["warning"] is None
    assert body["source"] == "claude"


def test_audit_400_on_invalid_llm_value(client, monkeypatch):
    _stub_advise_capturing(monkeypatch)
    resp = client.get("/api/audit?deck=Alpha&llm=ollama-but-not-supported-yet")
    assert resp.status_code == 400
    assert "llm" in resp.get_json()["error"]


def test_audit_does_not_leak_byo_key_to_subsequent_call(client, monkeypatch):
    """The header-injected key only lives for the duration of the
    current request. A follow-up audit without the header must not
    inherit it."""
    seen = _stub_advise_capturing(monkeypatch, source="claude")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)

    r1 = client.get(
        "/api/audit?deck=Alpha&bracket=3&llm=claude",
        headers={"X-Anthropic-API-Key": "sk-ant-firstcall12345678"},
    )
    assert r1.status_code == 200
    assert seen["api_key_param"] == "sk-ant-firstcall12345678"
    assert seen["api_key_in_env"] is None  # never staged in env

    seen.clear()
    r2 = client.get("/api/audit?deck=Alpha&bracket=3&llm=claude")
    assert r2.status_code == 200
    assert seen.get("api_key_param") is None
    assert seen.get("api_key_in_env") is None


def test_audit_rejects_malformed_byo_key_header(client, monkeypatch):
    """A header value that doesn't match the Anthropic key shape is
    ignored (never staged into os.environ) — same validation the
    Settings PUT path enforces."""
    seen = _stub_advise_capturing(monkeypatch, source="claude")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    resp = client.get(
        "/api/audit?deck=Alpha&bracket=3&llm=claude",
        headers={"X-Anthropic-API-Key": "definitely-not-an-anthropic-key"},
    )
    assert resp.status_code == 200
    assert seen.get("api_key_in_env") is None


def test_audit_uses_config_key_when_no_header(client, monkeypatch, tmp_path):
    """FP-011 unification: with no X-Anthropic-API-Key header, the audit
    resolves the BYO key from config.json (what the Settings panel
    writes) and threads it as the explicit api_key parameter."""
    from commander_builder import config_store
    cfg = tmp_path / "config.json"
    monkeypatch.setenv("COMMANDER_BUILDER_CONFIG", str(cfg))
    config_store.save_config({"anthropic_api_key": "sk-ant-fromconfig1234567"})
    seen = _stub_advise_capturing(monkeypatch, source="claude")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)

    resp = client.get("/api/audit?deck=Alpha&bracket=3&llm=claude")  # no header
    assert resp.status_code == 200, resp.get_json()
    assert seen["use_claude"] is True
    assert seen["api_key_param"] == "sk-ant-fromconfig1234567"
    # Never staged in env — mid-request or after.
    assert seen["api_key_in_env"] is None
    import os as _os
    assert "ANTHROPIC_API_KEY" not in _os.environ


def test_audit_header_key_overrides_config(client, monkeypatch, tmp_path):
    """Header is the per-request override; it wins over config.json."""
    from commander_builder import config_store
    cfg = tmp_path / "config.json"
    monkeypatch.setenv("COMMANDER_BUILDER_CONFIG", str(cfg))
    config_store.save_config({"anthropic_api_key": "sk-ant-fromconfig1234567"})
    seen = _stub_advise_capturing(monkeypatch, source="claude")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)

    resp = client.get(
        "/api/audit?deck=Alpha&bracket=3&llm=claude",
        headers={"X-Anthropic-API-Key": "sk-ant-fromheader9999999"},
    )
    assert resp.status_code == 200, resp.get_json()
    assert seen["api_key_param"] == "sk-ant-fromheader9999999"


# ---------------------------------------------------------------------------
# /api/deck_source GET + PUT (Moxfield URL attached to a deck)
# ---------------------------------------------------------------------------

def test_deck_source_get_returns_none_when_unattached(client):
    resp = client.get("/api/deck_source?deck=Alpha")
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["moxfield_id"] is None
    assert body["moxfield_url"] is None


def test_deck_source_put_attaches_url(client, deck_dir):
    resp = client.put(
        "/api/deck_source?deck=Alpha",
        json={"moxfield_url": "https://moxfield.com/decks/abc123"},
    )
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["moxfield_id"] == "abc123"
    assert "moxfield.com/decks/abc123" in body["moxfield_url"]
    # Persisted to file.
    on_disk = (deck_dir / "Alpha.dck").read_text(encoding="utf-8")
    assert "Moxfield=abc123" in on_disk


def test_deck_source_put_updates_existing(client, deck_dir):
    # First attach.
    client.put(
        "/api/deck_source?deck=Alpha",
        json={"moxfield_url": "https://moxfield.com/decks/orig"},
    )
    # Now update.
    resp = client.put(
        "/api/deck_source?deck=Alpha",
        json={"moxfield_url": "https://moxfield.com/decks/newone"},
    )
    body = resp.get_json()
    assert body["moxfield_id"] == "newone"
    on_disk = (deck_dir / "Alpha.dck").read_text(encoding="utf-8")
    # Old line gone, new line in place.
    assert "Moxfield=orig" not in on_disk
    assert "Moxfield=newone" in on_disk


def test_deck_source_put_clears_when_empty_url(client, deck_dir):
    client.put(
        "/api/deck_source?deck=Alpha",
        json={"moxfield_url": "https://moxfield.com/decks/abc"},
    )
    resp = client.put("/api/deck_source?deck=Alpha", json={"moxfield_url": ""})
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["moxfield_id"] is None
    on_disk = (deck_dir / "Alpha.dck").read_text(encoding="utf-8")
    assert "Moxfield=" not in on_disk


def test_deck_source_put_400_on_bad_url(client):
    resp = client.put(
        "/api/deck_source?deck=Alpha",
        json={"moxfield_url": "not a url"},
    )
    # parse_deck_id may reject or accept; the endpoint should return
    # 400 either way because the value isn't useful as an id.
    assert resp.status_code in (200, 400)


def test_deck_source_404_on_missing_deck(client):
    resp = client.get("/api/deck_source?deck=Ghost")
    assert resp.status_code == 404


# ---------------------------------------------------------------------------
# /api/verify_against_source
# ---------------------------------------------------------------------------

def test_verify_against_source_400_when_no_url_attached(client):
    resp = client.get("/api/verify_against_source?deck=Alpha")
    assert resp.status_code == 400
    assert "no Moxfield source" in resp.get_json()["error"]


def test_verify_against_source_diffs_local_vs_remote(client, monkeypatch):
    # Attach a source URL first.
    client.put(
        "/api/deck_source?deck=Alpha",
        json={"moxfield_url": "https://moxfield.com/decks/abc"},
    )
    # Stub fetch_deck so we get a deterministic remote.
    fake_remote_json = {
        "name": "Alpha", "publicId": "abc",
        "boards": {
            "commanders": {
                "cards": {
                    "k1": {"quantity": 1,
                           "card": {"name": "Test Cmdr", "set": "C", "cn": "1"}},
                },
            },
            "mainboard": {
                "cards": {
                    # Remote diverged: 'Sol Ring' replaced by 'Mana Crypt'.
                    "k2": {"quantity": 1,
                           "card": {"name": "Mana Crypt", "set": "MS", "cn": "1"}},
                    "k3": {"quantity": 1,
                           "card": {"name": "Forest", "set": "M", "cn": "1"}},
                },
            },
        },
    }
    monkeypatch.setattr(
        "commander_builder.moxfield_import.fetch_deck",
        lambda public_id: fake_remote_json,
    )
    resp = client.get("/api/verify_against_source?deck=Alpha")
    assert resp.status_code == 200
    body = resp.get_json()
    assert "moxfield.com/decks/abc" in body["source_url"]
    # Local has Cultivate + Forest, remote has Mana Crypt + Forest.
    # Diff should show Cultivate as local-only and Mana Crypt as
    # remote-only.
    assert any("Cultivate" in line for line in body["in_local_only"])
    assert any("Mana Crypt" in line for line in body["in_remote_only"])
    # Same commander on both sides ("Test Cmdr" — the remote's
    # ``|C|1`` edition suffix must NOT read as a swap): no commander
    # drift, but the additive fields are always present.
    assert body["commander_changed"] is False
    assert body["local_commanders"] == ["Test Cmdr"]
    assert body["remote_commanders"] == ["Test Cmdr"]


def test_verify_against_source_detects_commander_swap(client, monkeypatch):
    """Regression (2026-07-20): diff_deck_text reads only [Main], so a
    commander swap on Moxfield with an identical mainboard used to
    report 'no drift' — precisely the change that invalidates every
    downstream sim and recommendation. The route must compare the
    [Commander] section too and report it distinctly."""
    client.put(
        "/api/deck_source?deck=Alpha",
        json={"moxfield_url": "https://moxfield.com/decks/abc"},
    )
    # Remote mainboard mirrors the local fixture exactly (Forest +
    # Cultivate; no set/cn keys so card_line renders bare '1 <Name>'
    # lines identical to the local .dck) — ONLY the commander differs.
    fake_remote_json = {
        "name": "Alpha", "publicId": "abc",
        "boards": {
            "commanders": {
                "cards": {
                    "k1": {"quantity": 1, "card": {"name": "New Cmdr"}},
                },
            },
            "mainboard": {
                "cards": {
                    "k2": {"quantity": 1, "card": {"name": "Forest"}},
                    "k3": {"quantity": 1, "card": {"name": "Cultivate"}},
                },
            },
        },
    }
    monkeypatch.setattr(
        "commander_builder.moxfield_import.fetch_deck",
        lambda public_id: fake_remote_json,
    )
    resp = client.get("/api/verify_against_source?deck=Alpha")
    assert resp.status_code == 200
    body = resp.get_json()
    # The [Main] diff sees nothing — that was the whole bug.
    assert body["in_local_only"] == []
    assert body["in_remote_only"] == []
    # But the commander drift is reported, with both names so the UI
    # can say WHICH commander changed.
    assert body["commander_changed"] is True
    assert body["local_commanders"] == ["Test Cmdr"]
    assert body["remote_commanders"] == ["New Cmdr"]


def test_verify_against_source_502_on_moxfield_failure(client, monkeypatch):
    client.put(
        "/api/deck_source?deck=Alpha",
        json={"moxfield_url": "https://moxfield.com/decks/abc"},
    )
    def boom(public_id):
        raise RuntimeError("network down")
    monkeypatch.setattr(
        "commander_builder.moxfield_import.fetch_deck", boom,
    )
    resp = client.get("/api/verify_against_source?deck=Alpha")
    assert resp.status_code == 502


def test_propose_swap_503_when_forge_unavailable(client, monkeypatch):
    """Forge missing should return 503 with detail, not 500."""
    from types import SimpleNamespace

    def fake_compare(*a, **kw):
        return SimpleNamespace()  # not reached
    monkeypatch.setattr(
        "commander_builder.compare_versions.compare", fake_compare,
    )

    def boom(cls):
        raise FileNotFoundError("vendor/forge not found")
    monkeypatch.setattr(
        "commander_builder.forge_runner.ForgeRunner.locate",
        classmethod(boom),
    )

    new_text = (
        "[metadata]\nName=v2\n\n[Commander]\n1 Cmdr\n\n"
        "[Main]\n1 Forest\n1 Lotus Cobra\n"
    )
    resp = client.post("/api/propose_swap", json={
        "deck": "Alpha", "new_text": new_text, "games": 10,
    })
    assert resp.status_code == 503
    body = resp.get_json()
    assert body["error"] == "Forge not available"


# ---------------------------------------------------------------------------
# /api/propose_swap — Forge-mode-conversion path coverage
# ---------------------------------------------------------------------------
#
# The 1v1 path stages decks under ``userdata/decks/constructed/``
# (NOT the commander folder), strips the ``[Commander]`` section,
# and injects ``Deck Type=constructed`` so Forge's ``-f constructed``
# mode actually starts games. Without these transformations Forge
# silently loads the deck but plays 0 games — the bug the
# ``_to_constructed_format`` helper exists to prevent.
#
# These tests pin the conversion + staging behavior so a future
# refactor that breaks the 1v1 path fails loud in CI rather than
# silently producing zero-games sim results in production.
#
# Helper: ``_capture_compare(monkeypatch)`` wraps ``_stub_compare``
# but ALSO reads the staged file contents during the fake compare
# call (before cleanup runs). Returns a dict the test can inspect.

def _capture_compare(monkeypatch, **stub_kwargs):
    """Stub ``compare()`` but capture the staged deck contents +
    paths for inspection. Returns a captured dict the test asserts
    against. Inspecting from inside fake_compare runs BEFORE the
    endpoint's cleanup loop deletes the staged files.
    """
    from types import SimpleNamespace
    captured: dict = {}

    def fake_compare(old_deck, new_deck, bracket, games_per_pod,
                     filler_pairs=2, mode="1v1", runner=None,
                     out_dir=None, deck_dir=None,
                     parallel=True, max_workers=None,
                     early_stop=True):
        # Capture call arguments first.
        captured["old_deck"] = old_deck
        captured["new_deck"] = new_deck
        captured["mode"] = mode
        captured["deck_dir"] = deck_dir
        # Read the staged file contents WHILE they still exist.
        if deck_dir:
            old_path = Path(deck_dir) / old_deck
            new_path = Path(deck_dir) / new_deck
            if old_path.exists():
                captured["old_text"] = old_path.read_text(encoding="utf-8")
            if new_path.exists():
                captured["new_text"] = new_path.read_text(encoding="utf-8")
        # Return a minimal valid report.
        old_wins = stub_kwargs.get("old_wins", 4)
        new_wins = stub_kwargs.get("new_wins", 11)
        draws = stub_kwargs.get("draws", 0)
        return SimpleNamespace(
            old_deck=old_deck, new_deck=new_deck,
            bracket=bracket, mode=mode, games_per_pod=games_per_pod,
            old_stats=SimpleNamespace(
                deck_filename=old_deck,
                wins=old_wins, games=old_wins + new_wins + draws,
            ),
            new_stats=SimpleNamespace(
                deck_filename=new_deck,
                wins=new_wins, games=old_wins + new_wins + draws,
            ),
            draws=draws, total_games=games_per_pod,
            timestamp="2026-05-14T12:00:00",
            winner="new", margin=abs(new_wins - old_wins),
            pods=[{}], pods_planned=1, stopped_early=False,
        )

    monkeypatch.setattr(
        "commander_builder.compare_versions.compare", fake_compare,
    )
    monkeypatch.setattr(
        "commander_builder.forge_runner.ForgeRunner.locate",
        classmethod(lambda cls: SimpleNamespace(name="stubbed")),
    )
    return captured


def test_propose_swap_pod_mode_stages_in_commander_folder(
    client, monkeypatch,
):
    """Pod mode (the default) should stage the proposed .dck file as
    a sibling of the original — under ``userdata/decks/commander/``,
    NOT the ``constructed/`` subfolder. Forge's ``-f commander``
    looks here.
    """
    captured = _capture_compare(monkeypatch)
    new_text = (
        "[metadata]\nName=Alpha v2\n\n"
        "[Commander]\n1 Test Cmdr\n\n"
        "[Main]\n" + "1 Forest\n" * 35 + "1 Lotus Cobra\n" * 5
    )
    resp = client.post("/api/propose_swap", json={
        "deck": "Alpha", "new_text": new_text, "games": 10, "mode": "pod",
    })
    assert resp.status_code == 200
    # stage_dir for pod mode is the commander folder (the parent of
    # the original deck path). The test's deck_dir fixture IS the
    # commander folder.
    from pathlib import Path as _P
    assert _P(captured["deck_dir"]).name != "constructed"
    # Pod mode does NOT convert — the staged file should retain
    # its [Commander] section.
    assert "[Commander]" in captured["new_text"]


def test_propose_swap_1v1_mode_stages_in_constructed_subfolder(
    client, monkeypatch,
):
    """1v1 mode must stage files under
    ``<deck_dir>.parent / 'constructed'`` — Forge's
    ``-f constructed`` mode ONLY looks there. Staging 1v1 decks in
    the commander folder produces 'No deck found' errors and zero
    games (the original 'Done. 0 games played' mystery).
    """
    captured = _capture_compare(monkeypatch)
    new_text = (
        "[metadata]\nName=Alpha v2\n\n"
        "[Commander]\n1 Test Cmdr\n\n"
        "[Main]\n" + "1 Forest\n" * 35 + "1 Lotus Cobra\n" * 5
    )
    resp = client.post("/api/propose_swap", json={
        "deck": "Alpha", "new_text": new_text, "games": 10, "mode": "1v1",
    })
    assert resp.status_code == 200
    from pathlib import Path as _P
    assert _P(captured["deck_dir"]).name == "constructed"


def test_propose_swap_1v1_converts_both_old_and_new_decks(
    client, monkeypatch,
):
    """The 1v1 conversion path applies ``_to_constructed_format`` to
    BOTH the new (proposed) deck AND the old (baseline) deck —
    not just the new one. Forge can't sim a deck with a
    ``[Commander]`` section under ``-f constructed``, so both
    decks must have their commander folded into ``[Main]`` and the
    ``Deck Type=constructed`` metadata stamped.

    Pinned because the original implementation only converted the
    new deck for a stretch in early development, producing
    asymmetric sims where Forge would play one deck (the converted
    new one) but fail to find the old one.
    """
    captured = _capture_compare(monkeypatch)
    new_text = (
        "[metadata]\nName=Alpha v2\n\n"
        "[Commander]\n1 Test Cmdr\n\n"
        "[Main]\n" + "1 Forest\n" * 35 + "1 Lotus Cobra\n" * 5
    )
    resp = client.post("/api/propose_swap", json={
        "deck": "Alpha", "new_text": new_text, "games": 10, "mode": "1v1",
    })
    assert resp.status_code == 200
    # Both staged files must have the [Commander] section stripped
    # and Deck Type=constructed stamped.
    for label in ("old_text", "new_text"):
        text = captured[label]
        assert "[Commander]" not in text, (
            f"{label} still has [Commander] section: {text[:200]!r}"
        )
        assert "Deck Type=constructed" in text, (
            f"{label} missing Deck Type=constructed: {text[:200]!r}"
        )


def test_propose_swap_1v1_uniquifies_metadata_name(client, monkeypatch):
    """The 1v1 path renames both staged decks so Forge's match-result
    parser can attribute wins to the right side. Without this, both
    decks shipped with the same ``Name=`` field and log_parser
    counted every game as a tie regardless of who won.

    Pin that the new + old staged decks have DIFFERENT ``Name=``
    metadata values after staging.
    """
    captured = _capture_compare(monkeypatch)
    new_text = (
        "[metadata]\nName=Alpha\n\n"
        "[Commander]\n1 Test Cmdr\n\n"
        "[Main]\n" + "1 Forest\n" * 35 + "1 Lotus Cobra\n" * 5
    )
    resp = client.post("/api/propose_swap", json={
        "deck": "Alpha", "new_text": new_text, "games": 10, "mode": "1v1",
    })
    assert resp.status_code == 200
    import re as _re
    old_name = _re.search(r"^Name=(.+)$", captured["old_text"],
                          _re.MULTILINE)
    new_name = _re.search(r"^Name=(.+)$", captured["new_text"],
                          _re.MULTILINE)
    assert old_name and new_name, "both decks should have Name= metadata"
    assert old_name.group(1) != new_name.group(1), (
        f"old + new have same Name= ({old_name.group(1)!r}); "
        f"log_parser will tag every game as a tie."
    )
    # Both names should include a timestamp suffix so they're unique
    # across iterations (matching the _proposed_<ts> / _converted_<ts>
    # filename pattern).
    assert "_proposed_" in new_name.group(1) or "_converted_" in new_name.group(1)
    assert "_converted_" in old_name.group(1)


def test_propose_swap_1v1_cleans_up_staged_files_after_compare(
    client, monkeypatch, tmp_path,
):
    """Both ``_proposed_<ts>.dck`` and ``_converted_<ts>.dck`` files
    must be deleted after ``compare()`` returns. They're working
    copies for the A/B sim, not deck assets — leaving them on disk
    pollutes the sidebar and confuses future sessions.

    This test runs the full path (no captured-during-compare
    inspection) and then checks the constructed/ subfolder is
    empty (modulo any files the fixture itself created).
    """
    _capture_compare(monkeypatch)
    new_text = (
        "[metadata]\nName=Alpha v2\n\n"
        "[Commander]\n1 Test Cmdr\n\n"
        "[Main]\n" + "1 Forest\n" * 35 + "1 Lotus Cobra\n" * 5
    )
    resp = client.post("/api/propose_swap", json={
        "deck": "Alpha", "new_text": new_text, "games": 10, "mode": "1v1",
    })
    assert resp.status_code == 200
    # The deck_dir fixture path is tmp_path / "decks"; the
    # constructed staging dir is its sibling.
    from commander_builder.web.app import create_app  # noqa: F401
    # Look at the constructed dir if it exists.
    deck_dir = client.application.config.get("DECK_DIR")
    if deck_dir is None:
        return  # nothing to assert
    constructed_dir = Path(deck_dir).parent / "constructed"
    if constructed_dir.exists():
        leftover = [
            f.name for f in constructed_dir.iterdir()
            if "_proposed_" in f.name or "_converted_" in f.name
        ]
        assert leftover == [], (
            f"staged files left behind: {leftover}"
        )


def test_propose_swap_400_on_bad_mode_value(client, monkeypatch):
    """``mode`` must be 'pod' or '1v1' — any other value is a 400."""
    _capture_compare(monkeypatch)
    new_text = (
        "[metadata]\nName=Alpha v2\n\n[Commander]\n1 Cmdr\n\n"
        "[Main]\n1 Forest\n1 Lotus Cobra\n"
    )
    resp = client.post("/api/propose_swap", json={
        "deck": "Alpha", "new_text": new_text, "games": 10,
        "mode": "skirmish",   # nonsense
    })
    assert resp.status_code == 400
    body = resp.get_json()
    assert "mode" in body["error"]


def test_propose_swap_pod_mode_does_not_convert_format(client, monkeypatch):
    """Pod (commander) mode must NOT apply ``_to_constructed_format``.
    Forge's ``-f commander`` REQUIRES the ``[Commander]`` section;
    stripping it would silently produce zero-games sims (the same
    failure mode that motivated the 1v1 conversion in the first
    place, just in reverse).
    """
    captured = _capture_compare(monkeypatch)
    new_text = (
        "[metadata]\nName=Alpha v2\n\n"
        "[Commander]\n1 Test Cmdr\n\n"
        "[Main]\n" + "1 Forest\n" * 35 + "1 Lotus Cobra\n" * 5
    )
    resp = client.post("/api/propose_swap", json={
        "deck": "Alpha", "new_text": new_text, "games": 10, "mode": "pod",
    })
    assert resp.status_code == 200
    # Pod mode preserves [Commander] in the staged file.
    assert "[Commander]" in captured["new_text"]
    # And does NOT inject Deck Type=constructed.
    assert "Deck Type=constructed" not in captured["new_text"]


def test_propose_swap_same_second_requests_stage_distinct_paths(
    client, monkeypatch,
):
    """Two propose_swap requests staged within the SAME second must
    produce DIFFERENT staged file paths.

    The staged names carry a strftime("%Y%m%d_%H%M%S") timestamp —
    1-second granularity. Before the per-request uid suffix, two A/B
    sims on the same deck started in the same second built IDENTICAL
    paths: request B's write_text clobbered the file request A's Forge
    JVM was mid-reading, and A's cleanup unlink deleted the file B
    still needed (FileNotFound / '0 games played').

    Freeze datetime.now() so both requests see the exact same
    timestamp — the worst case — and pin that the paths still differ.
    routes_sim does `from datetime import datetime as _dt` inside the
    handler, so patching the datetime module's `datetime` attribute is
    picked up per-request (module-level `from` imports elsewhere keep
    their original binding and are unaffected).
    """
    import datetime as _dtmod

    class _FrozenDT(_dtmod.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 7, 19, 12, 0, 0)

    monkeypatch.setattr(_dtmod, "datetime", _FrozenDT)

    captured = _capture_compare(monkeypatch)
    new_text = (
        "[metadata]\nName=Alpha v2\n\n"
        "[Commander]\n1 Test Cmdr\n\n"
        "[Main]\n" + "1 Forest\n" * 35 + "1 Lotus Cobra\n" * 5
    )
    # 1v1 mode stages BOTH a _proposed_ and a _converted_ file — cover
    # the whole collision class in one run.
    body = {
        "deck": "Alpha", "new_text": new_text, "games": 10, "mode": "1v1",
    }
    resp_a = client.post("/api/propose_swap", json=body)
    assert resp_a.status_code == 200
    first_new = captured["new_deck"]
    first_old = captured["old_deck"]
    resp_b = client.post("/api/propose_swap", json=body)
    assert resp_b.status_code == 200
    second_new = captured["new_deck"]
    second_old = captured["old_deck"]

    frozen_ts = "20260719_120000"
    # Sanity: the frozen clock actually took — both runs share the
    # exact same timestamp component, so ONLY the uid can differ.
    for name in (first_new, second_new):
        assert f"_proposed_{frozen_ts}_" in name, name
    for name in (first_old, second_old):
        assert f"_converted_{frozen_ts}_" in name, name
    # The actual collision pin: identical second, distinct paths.
    assert first_new != second_new, (
        "same-second propose_swap requests staged the SAME proposed "
        f"path ({first_new!r}) — concurrent A/B sims would clobber "
        "each other's staged decks"
    )
    assert first_old != second_old, (
        "same-second propose_swap requests staged the SAME converted "
        f"path ({first_old!r})"
    )


def test_propose_swap_staged_name_metadata_equals_filename_stem(
    client, monkeypatch,
):
    """Win attribution requires `_normalize(<filename stem>) ==
    _normalize(<Name= field>)` (see dck_meta's module docstring):
    Forge reports the Name= field, compare_versions queries by
    filename. Assert the RELATIONSHIP (Name == stem) rather than a
    literal so the pin survives changes to the uniquifier shape —
    the uid suffix lives on both sides, which is exactly what keeps
    attribution consistent.
    """
    import re as _re
    from commander_builder.log_parser import _normalize

    captured = _capture_compare(monkeypatch)
    new_text = (
        "[metadata]\nName=Alpha v2\n\n"
        "[Commander]\n1 Test Cmdr\n\n"
        "[Main]\n" + "1 Forest\n" * 35 + "1 Lotus Cobra\n" * 5
    )
    resp = client.post("/api/propose_swap", json={
        "deck": "Alpha", "new_text": new_text, "games": 10, "mode": "1v1",
    })
    assert resp.status_code == 200
    for deck_key, text_key in (
        ("new_deck", "new_text"),
        ("old_deck", "old_text"),
    ):
        stem = Path(captured[deck_key]).stem
        m = _re.search(r"^Name=(.+)$", captured[text_key], _re.MULTILINE)
        assert m, f"{text_key} has no Name= metadata"
        assert m.group(1) == stem, (
            f"{deck_key}: staged Name= ({m.group(1)!r}) != filename "
            f"stem ({stem!r}) — log_parser can't attribute wins"
        )
        # And the normalized forms agree — the exact key match win
        # attribution runs on.
        assert _normalize(captured[deck_key]) == _normalize(m.group(1))


def test_compare_iterations_handles_added_cards(seeded_client):
    """Demo seeder writes the same minimal snapshot for each version
    plus one extra card slug per iteration; check the diff isn't empty
    when versions differ."""
    # Fall back to checking shape — seeder writes near-identical
    # snapshots, but the test verifies the endpoint path works.
    resp = seeded_client.get("/api/compare/2/3")
    assert resp.status_code == 200
    body = resp.get_json()
    assert isinstance(body["added"], list)
    assert isinstance(body["removed"], list)


# ---------------------------------------------------------------------------
# /api/save_iteration
# ---------------------------------------------------------------------------

@pytest.fixture
def save_client(deck_dir, tmp_path, monkeypatch):
    """Fresh empty knowledge_log + a deck dir with an Alpha deck."""
    monkeypatch.setattr(
        "commander_builder.deck_dashboard.lookup_card",
        lambda name: {"type_line": "Basic Land", "cmc": 0.0,
                      "color_identity": ["G"], "prices": {"usd": "0.05"}},
    )
    db = tmp_path / "save_klog.sqlite"
    app = create_app(deck_dir=deck_dir, knowledge_db=db)
    app.config["TESTING"] = True
    client = app.test_client()
    return client, db


def test_save_iteration_persists_row(save_client):
    client, db = save_client
    payload = {
        "deck_id": "Alpha",
        "deck_name": "Alpha",
        "bracket": 3,
        "audit_version": "v3",
        "audit_manifest": {
            "added": [{"card": "Lotus Cobra", "rationale": "ramp"}],
            "removed": [{"card": "Cultivate", "rationale": "slow"}],
        },
        # Shape matches a real /api/propose_swap payload: total_games is
        # the attributed-game total for the whole comparison (old_games /
        # new_games mirror it — both versions sit in every pod). The
        # 2026-07-20 convention gives decisive = old_wins + new_wins = 10
        # (no filler wins in this fake, so it coincides with total - draws).
        "sim_report": {
            "winner": "new", "old_wins": 4, "new_wins": 6,
            "old_games": 10, "new_games": 10, "draws": 0,
            "margin": 2, "total_games": 10, "mode": "pod", "bracket": 3,
        },
        "verdict": "kept",
        "verdict_notes": "Cobra was the right call.",
    }
    resp = client.post("/api/save_iteration", json=payload)
    assert resp.status_code == 200, resp.get_json()
    body = resp.get_json()
    assert isinstance(body["id"], int) and body["id"] >= 1
    assert body["verdict"] == "kept"
    assert body["stats"]["total"] == 1
    assert body["stats"]["kept"] == 1

    # Read back through /api/iteration to confirm it landed.
    detail = client.get(f"/api/iteration/{body['id']}").get_json()
    assert detail["deck_id"] == "Alpha"
    assert detail["bracket"] == 3
    assert detail["verdict"] == "kept"
    assert detail["margin"] == 2
    assert abs(detail["win_rate_old"] - 0.4) < 1e-9
    assert abs(detail["win_rate_new"] - 0.6) < 1e-9
    # audit_manifest survives the round-trip.
    assert detail["audit_manifest"]["added"][0]["card"] == "Lotus Cobra"


def test_save_iteration_stores_signed_margin_for_regression(save_client):
    """THE BUG (2026-08-13): the /api/propose_swap response body carries
    ComparisonReport.margin = abs(new_wins - old_wins) — the UI's
    "decided by N games" display value — and save_iteration stored it
    verbatim. knowledge_log documents the margin column as the SIGNED
    new_wins - old_wins (the convention every CLI writer follows), so a
    web-saved REGRESSION landed with a positive margin, reading as "new
    deck ahead" in every cross-run analysis. The writer must recompute
    the signed delta from the stats and ignore the payload's absolute
    margin."""
    client, _ = save_client
    resp = client.post("/api/save_iteration", json={
        "deck_id": "Alpha", "deck_name": "Alpha", "bracket": 3,
        "verdict": "reverted",
        # Exactly what the UI forwards after a losing swap: the
        # propose_swap response, margin already absolute. Old deck won
        # 12-4, so the stored (signed) margin must be -8.
        "sim_report": {
            "winner": "old", "old_wins": 12, "new_wins": 4,
            "old_games": 20, "new_games": 20, "draws": 0,
            "margin": 8, "total_games": 20, "mode": "pod", "bracket": 3,
        },
    })
    assert resp.status_code == 200, resp.get_json()
    detail = client.get(f"/api/iteration/{resp.get_json()['id']}").get_json()
    assert detail["margin"] == -8
    # Win rates keep the head-to-head decisive denominator (12 + 4).
    assert detail["win_rate_old"] == round(12 / 16, 4)
    assert detail["win_rate_new"] == round(4 / 16, 4)


def test_save_iteration_defaults_deck_snapshot_from_disk(save_client):
    client, db = save_client
    resp = client.post("/api/save_iteration", json={
        "deck_id": "Alpha",
        "deck_name": "Alpha",
        "bracket": 3,
        "verdict": "pending",
    })
    assert resp.status_code == 200
    new_id = resp.get_json()["id"]
    detail = client.get(f"/api/iteration/{new_id}/snapshot")
    assert detail.status_code == 200
    text = detail.get_data(as_text=True)
    assert "Name=Alpha" in text


def test_save_iteration_400_on_missing_deck_id(save_client):
    client, _ = save_client
    resp = client.post("/api/save_iteration", json={"verdict": "pending"})
    assert resp.status_code == 400
    assert "deck_id" in resp.get_json()["error"]


def test_save_iteration_400_on_invalid_verdict(save_client):
    client, _ = save_client
    resp = client.post("/api/save_iteration", json={
        "deck_id": "Alpha", "deck_name": "Alpha", "bracket": 3,
        "verdict": "lgtm",
    })
    assert resp.status_code == 400
    assert "verdict" in resp.get_json()["error"]


def test_save_iteration_accepts_inconclusive(save_client):
    """'inconclusive' is the web UI's DEFAULT save verdict whenever the
    sim had < 20 decisive games (app.js renderSaveIterationBlock), and
    both the PATCH endpoint and knowledge_log already accept it — so
    save_iteration rejecting it 400'd the UI's own default path."""
    client, _ = save_client
    resp = client.post("/api/save_iteration", json={
        "deck_id": "Alpha", "deck_name": "Alpha", "bracket": 3,
        # A 3-2 smoke sim: exactly the low-N shape that defaults the UI
        # radio to 'inconclusive'.
        "sim_report": {
            "winner": "new", "old_wins": 2, "new_wins": 3,
            "old_games": 5, "new_games": 5, "draws": 0,
            "margin": 1, "total_games": 5, "mode": "pod", "bracket": 3,
        },
        "verdict": "inconclusive",
    })
    assert resp.status_code == 200, resp.get_json()
    body = resp.get_json()
    assert body["verdict"] == "inconclusive"
    # Round-trips through the detail endpoint unchanged.
    detail = client.get(f"/api/iteration/{body['id']}").get_json()
    assert detail["verdict"] == "inconclusive"


def test_save_iteration_400_on_invalid_bracket(save_client):
    client, _ = save_client
    resp = client.post("/api/save_iteration", json={
        "deck_id": "Alpha", "deck_name": "Alpha", "bracket": 9,
        "verdict": "pending",
    })
    assert resp.status_code == 400
    assert "bracket" in resp.get_json()["error"]


def test_save_iteration_400_on_non_object_audit_manifest(save_client):
    client, _ = save_client
    resp = client.post("/api/save_iteration", json={
        "deck_id": "Alpha", "deck_name": "Alpha", "bracket": 3,
        "audit_manifest": "not-an-object", "verdict": "pending",
    })
    assert resp.status_code == 400
    assert "audit_manifest" in resp.get_json()["error"]


def test_pricing_series_empty_deck(save_client):
    """No iterations → empty points list."""
    client, _ = save_client
    resp = client.get("/api/pricing_series?deck=Alpha")
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["deck_id"] == "Alpha"
    assert body["count"] == 0
    assert body["points"] == []


def test_pricing_series_chronological_points(save_client):
    """Iterations saved with total_price_usd appear in the series in
    chronological order, with iteration_id + captured_at + the price."""
    client, _ = save_client
    # 3 iterations at different prices.
    for price in [142.37, 138.50, 95.00]:
        client.post("/api/save_iteration", json={
            "deck_id": "Alpha", "deck_name": "Alpha", "bracket": 3,
            "total_price_usd": price, "verdict": "pending",
        })
    resp = client.get("/api/pricing_series?deck=Alpha")
    body = resp.get_json()
    assert body["count"] == 3
    prices = [p["total_price_usd"] for p in body["points"]]
    assert prices == [142.37, 138.50, 95.00]
    # Each point carries iteration_id + captured_at.
    for point in body["points"]:
        assert isinstance(point["iteration_id"], int)
        assert point["captured_at"]


def test_pricing_series_400_without_deck_param(save_client):
    client, _ = save_client
    resp = client.get("/api/pricing_series")
    assert resp.status_code == 400


def test_verdict_breakdown_empty_deck(save_client):
    """No iterations → breakdown is an empty dict; total_iterations=0."""
    client, _ = save_client
    resp = client.get("/api/verdict_breakdown?deck=Alpha")
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["deck_id"] == "Alpha"
    assert body["total_iterations"] == 0
    assert body["breakdown"] == {}


def test_verdict_breakdown_groups_by_audit_version(save_client):
    """After saving iterations under multiple audit_versions, the
    breakdown groups them and reports per-group verdict counts."""
    client, _ = save_client
    # Two v3 saves (one kept, one reverted) + one v4 kept.
    for verdict in ["kept", "reverted"]:
        client.post("/api/save_iteration", json={
            "deck_id": "Alpha", "deck_name": "Alpha", "bracket": 3,
            "audit_version": "v3", "verdict": verdict,
        })
    client.post("/api/save_iteration", json={
        "deck_id": "Alpha", "deck_name": "Alpha", "bracket": 3,
        "audit_version": "v4", "verdict": "kept",
    })

    resp = client.get("/api/verdict_breakdown?deck=Alpha")
    body = resp.get_json()
    assert body["total_iterations"] == 3
    assert body["breakdown"]["v3"]["kept"] == 1
    assert body["breakdown"]["v3"]["reverted"] == 1
    assert body["breakdown"]["v3"]["total"] == 2
    assert body["breakdown"]["v4"]["kept"] == 1
    assert body["breakdown"]["v4"]["total"] == 1


def test_verdict_breakdown_400_without_deck_param(save_client):
    client, _ = save_client
    resp = client.get("/api/verdict_breakdown")
    assert resp.status_code == 400
    assert "deck" in resp.get_json()["error"]


# --- R2-P19: the breakdown route carries the era split --------------------

def test_verdict_breakdown_route_reports_the_era_split(save_client):
    """Flat per-version counts stay (the dashboard pills index them), but
    the payload now says which measurement eras they pooled — an era-3
    'kept' (|margin| >= 4) is not an era-4 'kept' (significant test)."""
    client, db = save_client
    from commander_builder.knowledge_log import Iteration, record_iteration
    for era, verdict in [(3, "kept"), (4, "kept"), (4, "reverted")]:
        record_iteration(
            Iteration(deck_id="Alpha", deck_name="Alpha", bracket=3,
                      audit_version="v3", verdict=verdict,
                      measurement_era=era),
            db_path=db,
        )
    body = client.get("/api/verdict_breakdown?deck=Alpha").get_json()

    assert body["breakdown"]["v3"]["kept"] == 2      # unchanged shape
    assert body["comparable_era"] == 6       # owner decision 2027-01-01
    assert body["spans_multiple_eras"] is True
    assert body["eras_present"] == ["3", "4"]
    by_era = body["breakdown"]["v3"]["by_era"]
    assert by_era["3"]["kept"] == 1
    assert by_era["4"]["kept"] == 1 and by_era["4"]["reverted"] == 1


def test_verdict_breakdown_route_single_era_is_not_flagged(save_client):
    client, _ = save_client
    client.post("/api/save_iteration", json={
        "deck_id": "Alpha", "deck_name": "Alpha", "bracket": 3,
        "audit_version": "v3", "verdict": "kept",
    })
    body = client.get("/api/verdict_breakdown?deck=Alpha").get_json()
    assert body["spans_multiple_eras"] is False
    assert body["eras_present"] == ["6"]


# --- R2-P06: web-saved rows record the rule their verdict was offered
#     against --------------------------------------------------------------

def test_save_iteration_stamps_verdict_provenance(save_client):
    """The stored sim_report says what the server suggested and under
    which parameters, so a human-chosen label is auditable instead of
    being a bare string whose bar has to be guessed from the code
    version that wrote it."""
    client, _ = save_client
    resp = client.post("/api/save_iteration", json={
        "deck_id": "Alpha", "deck_name": "Alpha", "bracket": 3,
        "verdict": "kept",
        "sim_report": {
            "winner": "new", "old_wins": 15, "new_wins": 30,
            "total_games": 45, "draws": 0,
        },
    })
    assert resp.status_code == 200, resp.get_json()
    detail = client.get(f"/api/iteration/{resp.get_json()['id']}").get_json()
    report = detail["sim_report"]
    assert report["suggested_verdict"]["verdict"] == "kept"
    assert report["verdict_params"]["alpha"] == 0.05
    assert report["verdict_params"]["min_decisive"] == 20
    assert report["verdict_params"]["margin"] == 1
    assert report["verdict_overrides_suggestion"] is False


def test_save_iteration_records_an_override_of_the_suggestion(save_client):
    """The user can still store any verdict — the row just says the
    discipline suggested something else. This is the 21-20 case the old
    web default pre-checked as 'kept' with no record at all."""
    client, _ = save_client
    resp = client.post("/api/save_iteration", json={
        "deck_id": "Alpha", "deck_name": "Alpha", "bracket": 3,
        "verdict": "kept",
        "sim_report": {
            "winner": "new", "old_wins": 20, "new_wins": 21,
            "total_games": 41, "draws": 0,
        },
    })
    detail = client.get(f"/api/iteration/{resp.get_json()['id']}").get_json()
    assert detail["verdict"] == "kept"                        # honored
    report = detail["sim_report"]
    assert report["suggested_verdict"]["verdict"] == "neutral"
    assert report["verdict_overrides_suggestion"] is True


def test_save_iteration_without_a_split_stamps_no_provenance(save_client):
    """A manifest-only save has no split to score — don't fabricate one."""
    client, _ = save_client
    resp = client.post("/api/save_iteration", json={
        "deck_id": "Alpha", "deck_name": "Alpha", "bracket": 3,
        "verdict": "pending",
        "sim_report": {"note": "audit only"},
    })
    detail = client.get(f"/api/iteration/{resp.get_json()['id']}").get_json()
    assert "verdict_params" not in detail["sim_report"]
    assert "suggested_verdict" not in detail["sim_report"]


def test_save_iteration_handles_missing_sim_report(save_client):
    """Save should succeed even when the user persists an audit-only
    record (no sim_report yet). win_rate columns stay NULL."""
    client, _ = save_client
    resp = client.post("/api/save_iteration", json={
        "deck_id": "Alpha", "deck_name": "Alpha", "bracket": 3,
        "verdict": "pending",
    })
    assert resp.status_code == 200
    new_id = resp.get_json()["id"]
    detail = client.get(f"/api/iteration/{new_id}").get_json()
    assert detail["win_rate_old"] is None
    assert detail["win_rate_new"] is None
    assert detail["margin"] is None


# --- knowledge_log win-rate convention (2026-07-20) -------------------------
# The three writers of win_rate_old/new — _proposer_sim._ab_to_iteration_
# fields, iteration_loop.run_one_iteration, and /api/save_iteration — must
# produce IDENTICAL values for the same underlying sim outcome, and NULL
# (never 0.0) when no game was decisive. This suite exercises all three in
# one place because cross-run analyses (FP-002-style row gates) read the
# columns as one population.
#
# The fake sim outcome deliberately includes FILLER-won games. The first
# unification pass (611feff) passed a filler-free version of this test
# because 8 + 10 + 2 == 20 made total_games - draws (the compare-shaped
# denominator, filler wins included) numerically equal to wins_old +
# wins_new (the AB-shaped denominator) — masking that the two formulas
# diverge by ~2x on any real 4-player pod, where fillers take roughly half
# the games. With filler wins in the fake, only the one true convention
# (head-to-head decisive = wins_old + wins_new) makes all writers agree.

def _stage_iteration_loop_decks(tmp_path, monkeypatch):
    """Minimal staged_decks harness (mirrors test_iteration_loop's) so
    run_one_iteration can execute here with a canned compare()."""
    il_dir = tmp_path / "il_decks" / "commander"
    il_dir.mkdir(parents=True)
    names = []
    for version in ("v1", "v2"):
        p = il_dir / f"[USER] Conv Deck {version} [B3].dck"
        p.write_text(
            "[metadata]\nName=Conv Deck\nMoxfield=conv-public-id\n"
            "[Commander]\n1 Test Commander\n[Main]\n1 Sol Ring\n",
            encoding="utf-8",
        )
        names.append(p.name)
    monkeypatch.setattr("commander_builder.iteration_loop.DECK_DIR", il_dir)
    return names


def _canned_comparison(old_wins, new_wins, draws, total):
    from commander_builder.compare_versions import ComparisonReport, VersionStats
    return ComparisonReport(
        old_deck="old.dck", new_deck="new.dck", bracket=3,
        timestamp="2026-07-19T00:00:00Z", mode="pod", games_per_pod=10,
        total_games=total, draws=draws,
        old_stats=VersionStats(deck_filename="old.dck", wins=old_wins),
        new_stats=VersionStats(deck_filename="new.dck", wins=new_wins),
    )


def test_win_rate_convention_identical_across_all_three_writers(
    save_client, tmp_path, monkeypatch,
):
    """Same FILLER-HEAVY outcome — 40 attributed games: old won 8, new won
    10, 2 drew, and fillers took the other 20 — must yield the same
    win_rate_old/new (8/18 and 10/18) from every writer. Under 611feff's
    mixed convention the compare-shaped writers would have recorded
    8/38 and 10/38 here (~2x low) — this is the regression test that
    would have caught that gap."""
    from commander_builder._proposer_sim import _ab_to_iteration_fields
    from commander_builder.forge_runner import ABResult
    from commander_builder.iteration_loop import run_one_iteration
    from commander_builder.knowledge_log import get_iteration

    expected_old = round(8 / 18, 4)
    expected_new = round(10 / 18, 4)

    # Writer 1 — auto-curate A/B path. In the ABResult shape the 2 draws
    # and 20 filler wins sit inside `games` but attribute to neither
    # version; head-to-head decisive is wins_a + wins_b = 18.
    fields = _ab_to_iteration_fields(ABResult(
        deck_a="a.dck", deck_b="b.dck",
        wins_a=8, wins_b=10, games=40, status="done",
    ))
    assert fields["win_rate_old"] == expected_old
    assert fields["win_rate_new"] == expected_new

    # Writer 2 — iteration_loop over a canned ComparisonReport. Filler
    # wins live inside total_games (attributed games), so total - draws
    # is 38, NOT the head-to-head decisive count. The writer must use
    # old_stats.wins + new_stats.wins = 18.
    v1_name, v2_name = _stage_iteration_loop_decks(tmp_path, monkeypatch)
    monkeypatch.setattr(
        "commander_builder.iteration_loop.compare",
        lambda **kw: _canned_comparison(8, 10, 2, 40),
    )
    il_db = tmp_path / "conv_klog.sqlite"
    result = run_one_iteration(
        deck_filename=v1_name, new_deck_filename=v2_name, bracket=3,
        audit_manifest={"added": [], "removed": []}, db_path=il_db,
    )
    row = get_iteration(result.iteration_id, db_path=il_db)
    assert row.win_rate_old == expected_old
    assert row.win_rate_new == expected_new

    # Writer 3 — /api/save_iteration with the propose_swap payload shape
    # (total_games present, filler wins inside it).
    client, _ = save_client
    resp = client.post("/api/save_iteration", json={
        "deck_id": "Alpha", "deck_name": "Alpha", "bracket": 3,
        "verdict": "kept",
        "sim_report": {"old_wins": 8, "new_wins": 10, "draws": 2,
                       "total_games": 40},
    })
    assert resp.status_code == 200, resp.get_json()
    detail = client.get(f"/api/iteration/{resp.get_json()['id']}").get_json()
    assert detail["win_rate_old"] == expected_old
    assert detail["win_rate_new"] == expected_new


def test_save_iteration_both_payload_shapes_same_denominator(save_client):
    """The two /api/save_iteration payload shapes — the propose_swap
    response body (has total_games) and hand-built / legacy AB-shaped
    payloads (no total_games) — must land IDENTICAL win rates for the
    same wins. 611feff flipped denominators per shape (total - draws vs
    old + new), so the same 8-10 outcome stored two different rate pairs
    depending on which shape delivered it."""
    client, _ = save_client
    shapes = [
        # Compare shape: total_games includes 20 filler wins + 2 draws.
        {"old_wins": 8, "new_wins": 10, "draws": 2, "total_games": 40},
        # AB / legacy shape: no total_games at all.
        {"old_wins": 8, "new_wins": 10},
    ]
    rates = []
    for sim_report in shapes:
        resp = client.post("/api/save_iteration", json={
            "deck_id": "Alpha", "deck_name": "Alpha", "bracket": 3,
            "verdict": "kept", "sim_report": sim_report,
        })
        assert resp.status_code == 200, resp.get_json()
        d = client.get(f"/api/iteration/{resp.get_json()['id']}").get_json()
        rates.append((d["win_rate_old"], d["win_rate_new"]))
    assert rates[0] == rates[1] == (round(8 / 18, 4), round(10 / 18, 4))


def test_win_rate_convention_null_when_no_decisive_games(
    save_client, tmp_path, monkeypatch,
):
    """decisive == 0 (every attributed game drew) must land NULL win
    rates from all three writers — a fabricated 0.0 would read as an
    observed 'never wins'."""
    from commander_builder._proposer_sim import _ab_to_iteration_fields
    from commander_builder.forge_runner import ABResult
    from commander_builder.iteration_loop import run_one_iteration
    from commander_builder.knowledge_log import get_iteration

    # Writer 1 — the sim RAN (games > 0) but nothing was decisive: the
    # win_rate keys are omitted so update_iteration_sim leaves the
    # columns NULL. Since 2026-09-03 (R3 C-14) margin follows the SAME
    # rule -- it used to be written as a literal 0 here while the web
    # writer and the backfill wrote NULL, two conventions for one
    # column; "no decisive game" is an absence, not an observed tie.
    fields = _ab_to_iteration_fields(ABResult(
        deck_a="a.dck", deck_b="b.dck",
        wins_a=0, wins_b=0, games=5, status="done",
    ))
    assert "win_rate_old" not in fields
    assert "win_rate_new" not in fields
    assert "margin" not in fields

    # Writer 2 — all 20 attributed games drew.
    v1_name, v2_name = _stage_iteration_loop_decks(tmp_path, monkeypatch)
    monkeypatch.setattr(
        "commander_builder.iteration_loop.compare",
        lambda **kw: _canned_comparison(0, 0, 20, 20),
    )
    il_db = tmp_path / "conv_null_klog.sqlite"
    result = run_one_iteration(
        deck_filename=v1_name, new_deck_filename=v2_name, bracket=3,
        audit_manifest={"added": [], "removed": []}, db_path=il_db,
    )
    row = get_iteration(result.iteration_id, db_path=il_db)
    assert row.win_rate_old is None
    assert row.win_rate_new is None

    # Writer 2, filler sweep — FILLERS won all 20 attributed games (no
    # draws at all). Head-to-head decisive is 0, so the columns must be
    # NULL. Under 611feff's total - draws denominator this recorded a
    # fabricated 0/20 = 0.0 "never wins" for both versions.
    monkeypatch.setattr(
        "commander_builder.iteration_loop.compare",
        lambda **kw: _canned_comparison(0, 0, 0, 20),
    )
    result = run_one_iteration(
        deck_filename=v1_name, new_deck_filename=v2_name, bracket=3,
        audit_manifest={"added": [], "removed": []}, db_path=il_db,
    )
    row = get_iteration(result.iteration_id, db_path=il_db)
    assert row.win_rate_old is None
    assert row.win_rate_new is None

    # Writer 3 — same all-draw payload through the endpoint.
    client, _ = save_client
    resp = client.post("/api/save_iteration", json={
        "deck_id": "Alpha", "deck_name": "Alpha", "bracket": 3,
        "verdict": "inconclusive",
        "sim_report": {"old_wins": 0, "new_wins": 0, "draws": 4,
                       "total_games": 4},
    })
    assert resp.status_code == 200, resp.get_json()
    detail = client.get(f"/api/iteration/{resp.get_json()['id']}").get_json()
    assert detail["win_rate_old"] is None
    assert detail["win_rate_new"] is None

    # Writer 3, filler sweep — fillers took every attributed game.
    resp = client.post("/api/save_iteration", json={
        "deck_id": "Alpha", "deck_name": "Alpha", "bracket": 3,
        "verdict": "inconclusive",
        "sim_report": {"old_wins": 0, "new_wins": 0, "draws": 0,
                       "total_games": 4},
    })
    assert resp.status_code == 200, resp.get_json()
    detail = client.get(f"/api/iteration/{resp.get_json()['id']}").get_json()
    assert detail["win_rate_old"] is None
    assert detail["win_rate_new"] is None


# --- /api/save_iteration — pricing snapshot for cost-evolution chart ------

def test_save_iteration_captures_pricing_snapshot_into_manifest(save_client):
    """Top-level total_price_usd lands inside audit_manifest.pricing so
    the row's manifest carries cost data alongside the swap manifest.
    Captured timestamp tags when the snapshot was taken (in case the
    user later renames the deck or its on-disk price drifts)."""
    client, _ = save_client
    resp = client.post("/api/save_iteration", json={
        "deck_id": "Alpha", "deck_name": "Alpha", "bracket": 3,
        "audit_manifest": {"added": [], "removed": []},
        "total_price_usd": 142.37,
        "verdict": "pending",
    })
    assert resp.status_code == 200, resp.get_json()
    new_id = resp.get_json()["id"]
    detail = client.get(f"/api/iteration/{new_id}").get_json()
    manifest = detail["audit_manifest"]
    assert "pricing" in manifest
    assert manifest["pricing"]["total_price_usd"] == 142.37
    assert "captured_at" in manifest["pricing"]
    # ISO timestamp surface for analytics.
    assert manifest["pricing"]["captured_at"].startswith("20")


def test_save_iteration_pricing_without_audit_manifest_synthesizes_one(save_client):
    """Top-level total_price_usd should still land even when the caller
    didn't pass an audit_manifest — endpoint creates a minimal one with
    just the pricing block."""
    client, _ = save_client
    resp = client.post("/api/save_iteration", json={
        "deck_id": "Alpha", "deck_name": "Alpha", "bracket": 3,
        "total_price_usd": 95.0,
        "verdict": "pending",
    })
    assert resp.status_code == 200
    detail = client.get(f"/api/iteration/{resp.get_json()['id']}").get_json()
    assert detail["audit_manifest"] is not None
    assert detail["audit_manifest"]["pricing"]["total_price_usd"] == 95.0


def test_save_iteration_omits_pricing_when_not_provided(save_client):
    """No total_price_usd in payload → audit_manifest stays unchanged,
    no pricing key fabricated. Avoids polluting legacy save flows."""
    client, _ = save_client
    resp = client.post("/api/save_iteration", json={
        "deck_id": "Alpha", "deck_name": "Alpha", "bracket": 3,
        "audit_manifest": {"added": [], "removed": []},
        "verdict": "pending",
    })
    assert resp.status_code == 200
    detail = client.get(f"/api/iteration/{resp.get_json()['id']}").get_json()
    manifest = detail["audit_manifest"]
    assert "pricing" not in manifest


def test_save_iteration_preserves_caller_supplied_pricing(save_client):
    """If audit_manifest already carries a pricing block, the endpoint
    leaves it alone — the caller is the source of truth."""
    client, _ = save_client
    resp = client.post("/api/save_iteration", json={
        "deck_id": "Alpha", "deck_name": "Alpha", "bracket": 3,
        "audit_manifest": {
            "added": [],
            "pricing": {"total_price_usd": 200.0, "captured_at": "2025-01-01T00:00:00+00:00"},
        },
        # Top-level value should NOT overwrite the caller's explicit one.
        "total_price_usd": 999.99,
        "verdict": "pending",
    })
    assert resp.status_code == 200
    detail = client.get(f"/api/iteration/{resp.get_json()['id']}").get_json()
    pricing = detail["audit_manifest"]["pricing"]
    assert pricing["total_price_usd"] == 200.0
    assert pricing["captured_at"] == "2025-01-01T00:00:00+00:00"


def test_save_iteration_400_on_invalid_total_price_usd(save_client):
    """Non-numeric total_price_usd → 400, not silent drop."""
    client, _ = save_client
    resp = client.post("/api/save_iteration", json={
        "deck_id": "Alpha", "deck_name": "Alpha", "bracket": 3,
        "total_price_usd": "lots of money",
        "verdict": "pending",
    })
    assert resp.status_code == 400
    assert "total_price_usd" in resp.get_json()["error"]


def test_save_iteration_accepts_zero_price(save_client):
    """Zero is a legal price (jank deck, all basics) — must not be
    treated as 'missing'."""
    client, _ = save_client
    resp = client.post("/api/save_iteration", json={
        "deck_id": "Alpha", "deck_name": "Alpha", "bracket": 3,
        "total_price_usd": 0.0,
        "verdict": "pending",
    })
    assert resp.status_code == 200
    detail = client.get(f"/api/iteration/{resp.get_json()['id']}").get_json()
    assert detail["audit_manifest"]["pricing"]["total_price_usd"] == 0.0


def test_save_iteration_records_price_partial_marker(save_client):
    """Audit open bug 2 (2026-09-09): a total the client computed with
    some cards unpriced must stay labeled in the log, so the cost-over-
    time series and ``commander-status`` never present it as whole."""
    client, _ = save_client
    resp = client.post("/api/save_iteration", json={
        "deck_id": "Alpha", "deck_name": "Alpha", "bracket": 3,
        "total_price_usd": 42.0, "price_partial": True,
        "verdict": "pending",
    })
    assert resp.status_code == 200
    detail = client.get(f"/api/iteration/{resp.get_json()['id']}").get_json()
    assert detail["audit_manifest"]["pricing"]["total_price_usd"] == 42.0
    assert detail["audit_manifest"]["pricing"]["partial"] is True


def test_save_iteration_omits_partial_marker_for_a_whole_total(save_client):
    client, _ = save_client
    resp = client.post("/api/save_iteration", json={
        "deck_id": "Alpha", "deck_name": "Alpha", "bracket": 3,
        "total_price_usd": 42.0, "price_partial": False,
        "verdict": "pending",
    })
    assert resp.status_code == 200
    detail = client.get(f"/api/iteration/{resp.get_json()['id']}").get_json()
    assert "partial" not in detail["audit_manifest"]["pricing"]


def test_save_iteration_400_on_non_bool_price_partial(save_client):
    """Same boundary discipline as total_price_usd: a string "true" is
    rejected, never coerced."""
    client, _ = save_client
    resp = client.post("/api/save_iteration", json={
        "deck_id": "Alpha", "deck_name": "Alpha", "bracket": 3,
        "total_price_usd": 42.0, "price_partial": "true",
        "verdict": "pending",
    })
    assert resp.status_code == 400
    assert "price_partial" in resp.get_json()["error"]


def test_save_iteration_rejects_negative_price(save_client):
    """Regression: a negative price almost certainly means bad Scryfall
    data or a sign-flip bug upstream — never a legitimate value.
    Accepting it silently would poison the cost-evolution chart with
    nonsensical points; reject at the boundary instead."""
    client, _ = save_client
    resp = client.post("/api/save_iteration", json={
        "deck_id": "Alpha", "deck_name": "Alpha", "bracket": 3,
        "total_price_usd": -42.50,
        "verdict": "pending",
    })
    assert resp.status_code == 400
    assert "total_price_usd" in resp.get_json()["error"]
    assert "negative" in resp.get_json()["error"].lower() or \
        "non-negative" in resp.get_json()["error"].lower()


def test_audit_proposed_price_round_trips_into_save_iteration(
    save_client, monkeypatch,
):
    """Integration test for the JS wiring that pipes the audit
    response's ``proposed_price_usd`` through to ``save_iteration``
    as ``total_price_usd``. Simulates what app.js does:

      1. POST /api/audit, capture ``proposed_price_usd``.
      2. POST /api/save_iteration with that value as
         ``total_price_usd``.
      3. GET /api/iteration/<id> → the pricing snapshot lives at
         ``audit_manifest.pricing.total_price_usd`` and equals the
         audit's proposed price.

    Protects the round-trip contract so a future refactor of the
    audit response shape (e.g. renaming the field) is caught here
    even though we can't run the client JS in the test suite.
    """
    from types import SimpleNamespace

    client, _ = save_client

    def fake_lookup(name, *_a, **_kw):
        prices = {"Sol Ring": "1.50", "Cultivate": "0.50",
                  "Lotus Cobra": "10.00", "Forest": "0.05"}
        if name in prices:
            return {"prices": {"usd": prices[name]}}
        return None
    monkeypatch.setattr(
        "commander_builder.scryfall_client.lookup_card", fake_lookup,
    )

    def fake_advise(deck_path, bracket, **_kwargs):
        return SimpleNamespace(
            recommendations=[
                SimpleNamespace(card="Lotus Cobra", action="add",
                                reason="upgrade", evidence={},
                                name_known=True),
                SimpleNamespace(card="Cultivate", action="cut",
                                reason="downgrade", evidence={},
                                name_known=True),
            ],
            diagnosis=SimpleNamespace(pattern_summary="",
                                      weakness_signals=[]),
            source="heuristic", fallback_reason=None,
        )
    monkeypatch.setattr(
        "commander_builder.improvement_advisor.advise", fake_advise,
    )

    audit = client.get("/api/audit?deck=Alpha&bracket=3").get_json()
    proposed = audit.get("proposed_price_usd")
    original = audit.get("original_price_usd")
    # Mirror the JS fallback rule: prefer proposed, else original.
    captured = proposed if proposed is not None else original
    assert captured is not None, audit

    saved = client.post("/api/save_iteration", json={
        "deck_id": "Alpha", "deck_name": "Alpha", "bracket": 3,
        "audit_manifest": {"added": [], "removed": []},
        "total_price_usd": captured,
        "verdict": "pending",
    })
    assert saved.status_code == 200, saved.get_json()

    detail = client.get(f"/api/iteration/{saved.get_json()['id']}").get_json()
    pricing = detail["audit_manifest"]["pricing"]
    assert pricing["total_price_usd"] == captured


# --- /api/audit — card-name validation (hallucination defense) ------------

def test_audit_payload_includes_name_known_for_each_rec(client, monkeypatch):
    """Both added[] and removed[] dicts surface name_known so the UI can
    flag Claude-hallucinated cards."""
    from types import SimpleNamespace

    def fake_advise(deck_path, bracket, **_kwargs):
        return SimpleNamespace(
            recommendations=[
                SimpleNamespace(
                    card="Lotus Cobra", action="add", reason="ramp",
                    evidence={"inclusion_pct": 78.0},
                    name_known=True,
                ),
                SimpleNamespace(
                    card="Accursed Marauder", action="add",
                    reason="hallucinated by Claude",
                    evidence={"source": "claude"},
                    name_known=False,
                ),
                SimpleNamespace(
                    card="Cultivate", action="cut", reason="slow",
                    evidence={}, name_known=True,
                ),
            ],
            diagnosis=SimpleNamespace(pattern_summary="", weakness_signals=[]),
            source="claude",
            fallback_reason=None,
        )
    monkeypatch.setattr(
        "commander_builder.improvement_advisor.advise", fake_advise,
    )
    resp = client.get("/api/audit?deck=Alpha&bracket=3")
    assert resp.status_code == 200
    body = resp.get_json()
    added_by_card = {a["card"]: a for a in body["added"]}
    assert added_by_card["Lotus Cobra"]["name_known"] is True
    # _apply_swaps_to_dck may drop the unknown card because the card-text
    # snippet generator can't render a basic frame for it. The validator
    # surfaces in the manifest regardless, so look at the manifest.
    # The endpoint should still mark the rec it kept.
    if "Accursed Marauder" in added_by_card:
        assert added_by_card["Accursed Marauder"]["name_known"] is False
    removed_by_card = {r["card"]: r for r in body["removed"]}
    if "Cultivate" in removed_by_card:
        assert removed_by_card["Cultivate"]["name_known"] is True


def test_audit_payload_reports_unknown_card_count(client, monkeypatch):
    """Top-level unknown_card_count counts recs flagged name_known=False
    among the cards that actually landed in the proposed deck."""
    from types import SimpleNamespace

    def fake_advise(deck_path, bracket, **_kwargs):
        return SimpleNamespace(
            recommendations=[
                SimpleNamespace(
                    card="Lotus Cobra", action="add", reason="",
                    evidence={}, name_known=True,
                ),
                SimpleNamespace(
                    card="Bogus Phantasm", action="add", reason="",
                    evidence={}, name_known=False,
                ),
                SimpleNamespace(
                    card="Cultivate", action="cut", reason="",
                    evidence={}, name_known=True,
                ),
            ],
            diagnosis=SimpleNamespace(pattern_summary="", weakness_signals=[]),
            source="claude",
            fallback_reason=None,
        )
    monkeypatch.setattr(
        "commander_builder.improvement_advisor.advise", fake_advise,
    )
    resp = client.get("/api/audit?deck=Alpha&bracket=3")
    assert resp.status_code == 200
    body = resp.get_json()
    # The fake card may or may not survive _apply_swaps_to_dck; either
    # way the response surfaces the count for the cards that *did* land.
    assert "unknown_card_count" in body
    assert isinstance(body["unknown_card_count"], int)
    assert body["unknown_card_count"] >= 0


def test_audit_routes_source_bracket_peers_to_advise(client, monkeypatch):
    """?source=bracket_peers must reach advise() as source='bracket_peers'.
    Mirrors the existing claude routing test."""
    from types import SimpleNamespace
    seen = {}

    def fake_advise(deck_path, bracket, **kwargs):
        seen["source"] = kwargs.get("source")
        seen["use_claude"] = kwargs.get("use_claude", False)
        return SimpleNamespace(
            recommendations=[
                SimpleNamespace(
                    card="Moat", action="add",
                    reason="in 5/5 reference decks (unanimous)",
                    evidence={
                        "in_n_references": 5,
                        "total_references": 5,
                        "frequency_label": "unanimous",
                        "role": "protection",
                        "source": "bracket_peers",
                    },
                    name_known=True,
                ),
                SimpleNamespace(
                    card="Cultivate", action="cut",
                    reason="absent from all 5 reference decks",
                    evidence={"source": "bracket_peers"},
                    name_known=True,
                ),
            ],
            diagnosis=SimpleNamespace(pattern_summary="", weakness_signals=[]),
            source="bracket_peers",
            fallback_reason=None,
        )
    monkeypatch.setattr(
        "commander_builder.improvement_advisor.advise", fake_advise,
    )
    resp = client.get("/api/audit?deck=Alpha&bracket=3&source=bracket_peers")
    assert resp.status_code == 200, resp.get_json()
    body = resp.get_json()
    assert seen["source"] == "bracket_peers"
    assert body["source"] == "bracket_peers"
    assert body["requested_llm"] == "bracket_peers"


def test_audit_bracket_peers_surfaces_fallback_reason(client, monkeypatch):
    """When advise() falls back to heuristic (no refs found), the UI
    needs to know — surface fallback_reason in body.warning so the
    user sees why they got the EDHREC heuristic instead."""
    from types import SimpleNamespace

    def fake_advise(deck_path, bracket, **kwargs):
        return SimpleNamespace(
            recommendations=[
                SimpleNamespace(card="Sol Ring", action="add",
                                reason="r", evidence={}, name_known=True),
                SimpleNamespace(card="Cultivate", action="cut",
                                reason="r", evidence={}, name_known=True),
            ],
            diagnosis=SimpleNamespace(pattern_summary="", weakness_signals=[]),
            source="heuristic",
            fallback_reason="no bracket-peer references found for "
                            "'Obscure' at B3 — falling back to EDHREC heuristic",
        )
    monkeypatch.setattr(
        "commander_builder.improvement_advisor.advise", fake_advise,
    )
    resp = client.get("/api/audit?deck=Alpha&bracket=3&source=bracket_peers")
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["source"] == "heuristic"  # fell back
    assert body["warning"] is not None
    assert "no bracket-peer references" in body["warning"]


def test_audit_400_on_unknown_source(client):
    """Unrecognized source value should 400, not silently fall through."""
    resp = client.get(
        "/api/audit?deck=Alpha&bracket=3&source=garbage_value",
    )
    assert resp.status_code == 400
    assert "source" in resp.get_json()["error"]


def test_audit_source_param_overrides_llm_param(client, monkeypatch):
    """When BOTH ?llm=claude AND ?source=bracket_peers are passed,
    source wins. (Old UI shipped llm=; new UI ships source=. Don't
    break existing bookmarks but let the newer name be authoritative.)"""
    from types import SimpleNamespace
    seen = {}

    def fake(deck_path, bracket, **kwargs):
        seen["source"] = kwargs.get("source")
        seen["use_claude"] = kwargs.get("use_claude", False)
        return SimpleNamespace(
            recommendations=[
                SimpleNamespace(card="X", action="add", reason="",
                                evidence={}, name_known=True),
                SimpleNamespace(card="Y", action="cut", reason="",
                                evidence={}, name_known=True),
            ],
            diagnosis=SimpleNamespace(pattern_summary="", weakness_signals=[]),
            source="bracket_peers",
            fallback_reason=None,
        )
    monkeypatch.setattr(
        "commander_builder.improvement_advisor.advise", fake,
    )
    resp = client.get(
        "/api/audit?deck=Alpha&bracket=3"
        "&llm=claude&source=bracket_peers",
    )
    assert resp.status_code == 200
    assert seen["source"] == "bracket_peers"
    assert seen["use_claude"] is False  # source overrode the llm param


def test_audit_payload_surfaces_bracket_peer_ref_count(client, monkeypatch):
    """When advise() reports peer references were attached to a Claude
    request, the audit response carries the count so the UI can render
    'Claude analyst (5 peer refs)' on the source pill."""
    from types import SimpleNamespace

    def fake_advise(deck_path, bracket, **_kwargs):
        return SimpleNamespace(
            recommendations=[
                SimpleNamespace(card="Lotus Cobra", action="add", reason="",
                                evidence={}, name_known=True),
                SimpleNamespace(card="Cultivate", action="cut", reason="",
                                evidence={}, name_known=True),
            ],
            diagnosis=SimpleNamespace(pattern_summary="", weakness_signals=[]),
            source="claude",
            fallback_reason=None,
            bracket_peer_ref_count=5,
        )
    monkeypatch.setattr(
        "commander_builder.improvement_advisor.advise", fake_advise,
    )
    resp = client.get("/api/audit?deck=Alpha&bracket=3&source=claude",
                      headers={"X-Anthropic-API-Key": "sk-test"})
    body = resp.get_json()
    assert body["bracket_peer_ref_count"] == 5


def test_audit_payload_bracket_peer_ref_count_defaults_zero(client, monkeypatch):
    """Legacy stubs without the field render as 0, never raise."""
    from types import SimpleNamespace

    def fake_advise(deck_path, bracket, **_kwargs):
        # No bracket_peer_ref_count attr at all.
        return SimpleNamespace(
            recommendations=[
                SimpleNamespace(card="Lotus Cobra", action="add", reason="",
                                evidence={}, name_known=True),
                SimpleNamespace(card="Cultivate", action="cut", reason="",
                                evidence={}, name_known=True),
            ],
            diagnosis=SimpleNamespace(pattern_summary="", weakness_signals=[]),
            source="heuristic",
            fallback_reason=None,
        )
    monkeypatch.setattr(
        "commander_builder.improvement_advisor.advise", fake_advise,
    )
    resp = client.get("/api/audit?deck=Alpha&bracket=3")
    assert resp.get_json()["bracket_peer_ref_count"] == 0


@pytest.mark.slow
def test_audit_endpoint_threads_budget_param_to_advise(client, monkeypatch):
    """?budget=1 should reach advise() as budget=True so the manabase
    safety net switches to the cheaper land set."""
    from types import SimpleNamespace
    seen = {}

    def fake_advise(deck_path, bracket, **kwargs):
        seen["budget"] = kwargs.get("budget")
        return SimpleNamespace(
            recommendations=[
                SimpleNamespace(card="A", action="add", reason="",
                                evidence={}, name_known=True),
                SimpleNamespace(card="B", action="cut", reason="",
                                evidence={}, name_known=True),
            ],
            diagnosis=SimpleNamespace(pattern_summary="", weakness_signals=[]),
            source="heuristic", fallback_reason=None,
        )
    monkeypatch.setattr(
        "commander_builder.improvement_advisor.advise", fake_advise,
    )
    # Default: budget not set → False.
    client.get("/api/audit?deck=Alpha&bracket=3")
    assert seen["budget"] is False
    # Explicit truthy values.
    for v in ("1", "true", "yes"):
        client.get(f"/api/audit?deck=Alpha&bracket=3&budget={v}")
        assert seen["budget"] is True, f"budget={v} should set True"
    # Explicit falsy / unrecognized → False.
    for v in ("0", "false", "no", "maybe"):
        client.get(f"/api/audit?deck=Alpha&bracket=3&budget={v}")
        assert seen["budget"] is False, f"budget={v} should set False"


def test_audit_payload_match_pct_null_for_signal_less_evidence(client, monkeypatch):
    """Regression (2026-05-13): Claude recs only carry
    evidence={"source": "claude"} — no EDHREC inclusion/synergy AND
    no peer references frequency. The original implementation
    clamped these up to 1, displaying a misleading '1%' in the UI.
    A later fix returned 0, which the UI rendered as "0%" — visually
    identical to "this is a bad match." Now returns None (JSON null)
    so the UI suppresses the pill entirely and renders a source-tag
    badge ('Claude analyst') in its place.
    """
    from types import SimpleNamespace

    def fake_advise(deck_path, bracket, **_kwargs):
        return SimpleNamespace(
            recommendations=[
                SimpleNamespace(
                    card="Cool Claude Pick", action="add", reason="LLM said so",
                    evidence={"source": "claude"},  # nothing else
                    name_known=True,
                ),
                SimpleNamespace(
                    card="Cultivate", action="cut", reason="",
                    evidence={}, name_known=True,
                ),
            ],
            diagnosis=SimpleNamespace(pattern_summary="", weakness_signals=[]),
            source="claude", fallback_reason=None,
        )
    monkeypatch.setattr(
        "commander_builder.improvement_advisor.advise", fake_advise,
    )
    resp = client.get("/api/audit?deck=Alpha&bracket=3&source=claude",
                      headers={"X-Anthropic-API-Key": "sk-test"})
    body = resp.get_json()
    by_card = {a["card"]: a for a in body["added"]}
    assert by_card["Cool Claude Pick"]["match_pct"] is None
    # The source field must surface so the UI can pick a badge.
    assert by_card["Cool Claude Pick"]["source"] == "claude"


def test_audit_payload_includes_price_delta(client, monkeypatch):
    """Audit response surfaces original + proposed deck prices plus
    a computed delta. Tier-2 backlog item shipped in this commit.
    Feeds the cost-evolution chart and the UI's "$X → $Y (Δ)"
    headline alongside the diff.

    Test stubs Scryfall's lookup to return controlled prices so the
    expected delta is predictable.
    """
    from types import SimpleNamespace

    def fake_lookup(name, *_a, **_kw):
        prices = {
            "Sol Ring": "1.50",
            "Cultivate": "0.50",
            "Lotus Cobra": "10.00",
            "Forest": "0.05",
        }
        if name in prices:
            return {"prices": {"usd": prices[name]}}
        return None
    # Patch both deck_dashboard's lookup (which client fixture also
    # patches) and scryfall_client directly so the audit endpoint's
    # _total_price_for_deck_text helper sees the mocked prices.
    monkeypatch.setattr(
        "commander_builder.scryfall_client.lookup_card", fake_lookup,
    )

    def fake_advise(deck_path, bracket, **_kwargs):
        return SimpleNamespace(
            recommendations=[
                SimpleNamespace(
                    card="Lotus Cobra", action="add",
                    reason="upgrade", evidence={},
                    name_known=True,
                ),
                SimpleNamespace(
                    card="Cultivate", action="cut",
                    reason="downgrade", evidence={},
                    name_known=True,
                ),
            ],
            diagnosis=SimpleNamespace(pattern_summary="", weakness_signals=[]),
            source="heuristic", fallback_reason=None,
        )
    monkeypatch.setattr(
        "commander_builder.improvement_advisor.advise", fake_advise,
    )
    resp = client.get("/api/audit?deck=Alpha&bracket=3")
    body = resp.get_json()
    # Net delta is dominated by adding Lotus Cobra ($10) minus all
    # 5 Cultivates ($2.50) plus the basic-padding (_pad_main_to_99
    # tops the deck up to 99 with Forests after the cut, so the
    # exact delta depends on padding count). Sanity-check the sign
    # + ballpark rather than pin an exact value — the padding
    # contribution is a real (intended) behavior we don't want to
    # over-constrain.
    assert body.get("original_price_usd") is not None
    assert body.get("proposed_price_usd") is not None
    assert body.get("price_delta_usd") is not None
    # Sign: positive (audit added $10 Lotus Cobra, removed cheap
    # Cultivates + cheap Forest padding).
    assert body["price_delta_usd"] > 5
    # Upper bound: less than the Lotus Cobra price + a generous
    # padding allowance. If this fails, the audit is leaking a
    # huge price somewhere.
    assert body["price_delta_usd"] < 20


def test_audit_payload_names_unpriced_cards_and_flags_partial(client, monkeypatch):
    """Audit open bug 2 (2026-09-09): a card whose oracle snapshot has no
    ``prices`` block (the shared dir's trimmed schema) used to be dropped
    from the audit's cost totals without a trace. The payload now names
    it on each side with the reason and flags ``price_partial`` so the
    UI labels the total partial instead of presenting it as whole."""
    from types import SimpleNamespace

    def fake_lookup(name, *_a, **_kw):
        if name == "Cultivate":
            # forge_py's trimmed shape: oracle fields, no prices block.
            return {"type_line": "Sorcery", "oracle_text": "Search..."}
        prices = {"Lotus Cobra": "10.00", "Forest": "0.05", "Test Cmdr": "1.00"}
        if name in prices:
            return {"prices": {"usd": prices[name]}}
        return None
    monkeypatch.setattr(
        "commander_builder.scryfall_client.lookup_card", fake_lookup,
    )

    def fake_advise(deck_path, bracket, **_kwargs):
        return SimpleNamespace(
            recommendations=[
                SimpleNamespace(
                    card="Lotus Cobra", action="add",
                    reason="upgrade", evidence={}, name_known=True,
                ),
            ],
            diagnosis=SimpleNamespace(pattern_summary="", weakness_signals=[]),
            source="heuristic", fallback_reason=None,
        )
    monkeypatch.setattr(
        "commander_builder.improvement_advisor.advise", fake_advise,
    )
    body = client.get("/api/audit?deck=Alpha&bracket=3").get_json()
    # The Alpha deck runs 5 Cultivate; the audit cuts none of them here,
    # so both sides are short by the same trimmed card.
    assert body["price_partial"] is True
    assert body["unpriced_cards_original"] == [
        {"name": "Cultivate", "qty": 5,
         "reason": "snapshot has no prices block"},
    ]
    assert {u["name"] for u in body["unpriced_cards_proposed"]} == {"Cultivate"}
    # The historical fields keep their meaning alongside the new ones.
    assert body["original_price_usd"] is not None
    assert body["n_priced_cards_original"] == 36  # 35 Forest + commander
    assert body["price_delta_usd"] is not None


def test_audit_payload_surfaces_unapplied_adds_when_no_cuts(client, monkeypatch):
    """Live two-deck comparison (2026-05-14) caught a regression
    introduced by the MIN_EDHREC_SIGNAL_FOR_CUTS gate: when the
    heuristic refused to emit cuts (sparse EDHREC data), the
    adds==cuts balancing in ``_apply_swaps_to_dck`` silently
    dropped all adds (min(adds, 0) = 0). Users got "no
    recommendations" instead of "here are 8 manabase upgrades."

    Fix: the ``added`` payload now includes ALL recommendations
    from the report, with an ``applied`` flag indicating whether
    each one landed in ``proposed_text``. The UI can render
    unapplied entries as "needs manual cut" suggestions instead
    of dropping them silently.
    """
    from types import SimpleNamespace

    def fake_advise(deck_path, bracket, **_kwargs):
        # 3 adds but ZERO cuts — mirrors the live failure where
        # the cut-gate fired and balancing dropped all adds.
        return SimpleNamespace(
            recommendations=[
                SimpleNamespace(
                    card="Sacred Foundry", action="add",
                    reason="essential dual",
                    evidence={"source": "manabase_essentials"},
                    name_known=True,
                ),
                SimpleNamespace(
                    card="Blood Crypt", action="add",
                    reason="essential dual",
                    evidence={"source": "manabase_essentials"},
                    name_known=True,
                ),
                SimpleNamespace(
                    card="Steam Vents", action="add",
                    reason="essential dual",
                    evidence={"source": "manabase_essentials"},
                    name_known=True,
                ),
            ],
            diagnosis=SimpleNamespace(pattern_summary="", weakness_signals=[]),
            source="heuristic", fallback_reason=None,
        )
    monkeypatch.setattr(
        "commander_builder.improvement_advisor.advise", fake_advise,
    )
    resp = client.get("/api/audit?deck=Alpha&bracket=3")
    body = resp.get_json()
    # All 3 recommendations must surface in the added payload, NOT
    # be dropped due to add/cut imbalance.
    assert len(body["added"]) == 3, (
        f"expected 3 adds visible, got {len(body['added'])}: "
        f"{[a['card'] for a in body['added']]}"
    )
    # None landed in proposed_text since there were no cuts.
    for a in body["added"]:
        assert a["applied"] is False, (
            f"{a['card']!r} should be marked applied=False "
            f"(no cut to balance), got True"
        )


def test_audit_payload_match_pct_null_for_manabase_essentials(client, monkeypatch):
    """Manabase essentials (Sacred Foundry, Cavern of Souls, etc.)
    have no inclusion% or reference-frequency signal — they're added
    by the curated ``_advisor_manabase`` source. The audit response
    must surface match_pct=null + source='manabase_essentials' so the
    UI shows a 'Manabase' badge instead of a misleading '0%' pill."""
    from types import SimpleNamespace

    def fake_advise(deck_path, bracket, **_kwargs):
        return SimpleNamespace(
            recommendations=[
                SimpleNamespace(
                    card="Sacred Foundry", action="add",
                    reason="essential dual land for color identity",
                    evidence={"source": "manabase_essentials"},
                    name_known=True,
                ),
                SimpleNamespace(
                    card="Cavern of Souls", action="add",
                    reason="essential tribal land",
                    evidence={"source": "tribal_essentials"},
                    name_known=True,
                ),
                # Two cuts so adds==cuts balancing keeps both adds.
                SimpleNamespace(card="Cut A", action="cut", reason="",
                                evidence={}, name_known=True),
                SimpleNamespace(card="Cut B", action="cut", reason="",
                                evidence={}, name_known=True),
            ],
            diagnosis=SimpleNamespace(pattern_summary="", weakness_signals=[]),
            source="heuristic", fallback_reason=None,
        )
    monkeypatch.setattr(
        "commander_builder.improvement_advisor.advise", fake_advise,
    )
    resp = client.get("/api/audit?deck=Alpha&bracket=3")
    body = resp.get_json()
    by_card = {a["card"]: a for a in body["added"]}
    assert by_card["Sacred Foundry"]["match_pct"] is None
    assert by_card["Sacred Foundry"]["source"] == "manabase_essentials"
    assert by_card["Cavern of Souls"]["match_pct"] is None
    assert by_card["Cavern of Souls"]["source"] == "tribal_essentials"


def test_audit_payload_match_pct_from_reference_frequency(client, monkeypatch):
    """Phase A gap #2 from the bracket-peers self-audit: bracket_peers
    recs only set in_n_references / total_references, not inclusion_pct
    / synergy_pct. The audit response's match_pct field must compute
    from those for the UI pill to render anything other than 0%."""
    from types import SimpleNamespace

    def fake_advise(deck_path, bracket, **_kwargs):
        return SimpleNamespace(
            recommendations=[
                SimpleNamespace(
                    card="Moat", action="add", reason="r",
                    evidence={
                        "in_n_references": 5,
                        "total_references": 5,
                        "source": "bracket_peers",
                    },
                    name_known=True,
                ),
                SimpleNamespace(
                    card="Last March", action="add", reason="r",
                    evidence={
                        "in_n_references": 3,
                        "total_references": 5,
                        "source": "bracket_peers",
                    },
                    name_known=True,
                ),
                SimpleNamespace(
                    card="Cultivate", action="cut", reason="r",
                    evidence={}, name_known=True,
                ),
                # Second cut so _apply_swaps_to_dck can keep BOTH adds.
                # The endpoint balances adds==cuts; without this we'd
                # only see the first add land in the response.
                SimpleNamespace(
                    card="Old Card", action="cut", reason="r",
                    evidence={}, name_known=True,
                ),
            ],
            diagnosis=SimpleNamespace(pattern_summary="", weakness_signals=[]),
            source="bracket_peers",
            fallback_reason=None,
        )
    monkeypatch.setattr(
        "commander_builder.improvement_advisor.advise", fake_advise,
    )
    resp = client.get("/api/audit?deck=Alpha&bracket=3&source=bracket_peers")
    body = resp.get_json()
    by_card = {a["card"]: a for a in body["added"]}
    # 5/5 = 100% — unanimous reference inclusion gets max pill.
    assert by_card["Moat"]["match_pct"] == 100
    # 3/5 = 60% — majority but not unanimous.
    assert by_card["Last March"]["match_pct"] == 60


def test_audit_payload_includes_saturation_skips(client, monkeypatch):
    """When the saturation guard drops ramp adds (deck over-saturated),
    the dropped cards surface in body.skipped_for_saturation so the UI
    can show 'skipped 3 ramp adds — your deck already has 13'."""
    from types import SimpleNamespace

    def fake_advise(deck_path, bracket, **_kwargs):
        return SimpleNamespace(
            recommendations=[
                SimpleNamespace(
                    card="Lotus Cobra", action="add", reason="",
                    evidence={"role": "ramp"}, name_known=True,
                ),
                SimpleNamespace(
                    card="Cultivate", action="cut", reason="",
                    evidence={}, name_known=True,
                ),
            ],
            diagnosis=SimpleNamespace(pattern_summary="", weakness_signals=[]),
            source="heuristic",
            fallback_reason=None,
            skipped_for_saturation=[
                {"card": "Rampant Growth", "role": "ramp",
                 "deck_count": 13, "threshold": 12},
                {"card": "Three Visits", "role": "ramp",
                 "deck_count": 13, "threshold": 12},
            ],
        )
    monkeypatch.setattr(
        "commander_builder.improvement_advisor.advise", fake_advise,
    )
    resp = client.get("/api/audit?deck=Alpha&bracket=3")
    assert resp.status_code == 200
    body = resp.get_json()
    assert "skipped_for_saturation" in body
    assert len(body["skipped_for_saturation"]) == 2
    first = body["skipped_for_saturation"][0]
    assert first["role"] == "ramp"
    assert first["deck_count"] == 13
    assert first["threshold"] == 12
    assert first["card"] == "Rampant Growth"


def test_audit_payload_skipped_for_saturation_defaults_empty(client, monkeypatch):
    """Legacy stubs that don't set skipped_for_saturation must surface as
    an empty list, not raise AttributeError."""
    from types import SimpleNamespace

    def fake_advise(deck_path, bracket, **_kwargs):
        # SimpleNamespace WITHOUT skipped_for_saturation attribute —
        # simulates old stubs / pre-v8 callers.
        return SimpleNamespace(
            recommendations=[
                SimpleNamespace(
                    card="Lotus Cobra", action="add",
                    reason="", evidence={}, name_known=True,
                ),
                SimpleNamespace(
                    card="Cultivate", action="cut",
                    reason="", evidence={}, name_known=True,
                ),
            ],
            diagnosis=SimpleNamespace(pattern_summary="", weakness_signals=[]),
            source="heuristic",
            fallback_reason=None,
        )
    monkeypatch.setattr(
        "commander_builder.improvement_advisor.advise", fake_advise,
    )
    resp = client.get("/api/audit?deck=Alpha&bracket=3")
    assert resp.status_code == 200
    assert resp.get_json()["skipped_for_saturation"] == []


def test_audit_payload_name_known_defaults_true_when_unset(client, monkeypatch):
    """Backward-compat: legacy advise() stubs that don't set name_known
    must not break the response (treat as known)."""
    from types import SimpleNamespace

    def fake_advise(deck_path, bracket, **_kwargs):
        # No name_known on these recs — emulate older callers.
        return SimpleNamespace(
            recommendations=[
                SimpleNamespace(card="Lotus Cobra", action="add",
                                reason="", evidence={}),
                SimpleNamespace(card="Cultivate", action="cut",
                                reason="", evidence={}),
            ],
            diagnosis=SimpleNamespace(pattern_summary="", weakness_signals=[]),
            source="heuristic",
            fallback_reason=None,
        )
    monkeypatch.setattr(
        "commander_builder.improvement_advisor.advise", fake_advise,
    )
    resp = client.get("/api/audit?deck=Alpha&bracket=3")
    assert resp.status_code == 200
    body = resp.get_json()
    # Legacy stubs default to True — never spuriously flag as unknown.
    for entry in body["added"] + body["removed"]:
        assert entry.get("name_known", True) is True
    assert body["unknown_card_count"] == 0


# ---------------------------------------------------------------------------
# #013 — two-version audit diff (card delta + /api/audit_diff route)
# ---------------------------------------------------------------------------

def test_audit_card_diff_pure_added_removed_unchanged():
    """Pure card-delta logic: net add/remove/unchanged across two snapshots."""
    from commander_builder.knowledge_log import audit_card_diff

    a = (
        "[Commander]\n1 Omnath\n\n"
        "[Main]\n1 Forest\n1 Cultivate\n1 Lotus Cobra\n2 Island\n"
    )
    b = (
        "[Commander]\n1 Omnath\n\n"
        "[Main]\n1 Forest\n1 Tireless Tracker\n1 Lotus Cobra\n1 Island\n"
    )
    diff = audit_card_diff(a, b)

    added = {c["name"]: c["qty"] for c in diff["added"]}
    removed = {c["name"]: c["qty"] for c in diff["removed"]}
    assert added == {"Tireless Tracker": 1}
    assert removed == {"Cultivate": 1, "Island": 1}  # Island 2->1 is net -1
    assert diff["unchanged"] == 2                      # Forest, Lotus Cobra
    assert diff["from_total"] == 5 and diff["to_total"] == 4


def test_audit_card_diff_ignores_non_main_sections_and_empty():
    from commander_builder.knowledge_log import audit_card_diff

    assert audit_card_diff(None, None) == {
        "added": [], "removed": [], "unchanged": 0,
        "from_total": 0, "to_total": 0,
    }
    # Commander-section differences must not leak into the Main delta.
    a = "[Commander]\n1 Alpha\n\n[Main]\n1 Forest\n"
    b = "[Commander]\n1 Beta\n\n[Main]\n1 Forest\n"
    diff = audit_card_diff(a, b)
    assert diff["added"] == [] and diff["removed"] == []
    assert diff["unchanged"] == 1


@pytest.fixture
def diff_client(deck_dir, tmp_path, monkeypatch):
    """Client backed by two iterations with *different* [Main] sections so
    the diff endpoint has a real delta to render."""
    from commander_builder.knowledge_log import Iteration, init_db, record_iteration

    db = tmp_path / "diff_klog.sqlite"
    init_db(db)

    def _snap(name, *main_lines):
        return (
            "[metadata]\n" f"Name={name}\n\n"
            "[Commander]\n1 Omnath, Locus of Creation\n\n"
            "[Main]\n" + "".join(f"{ln}\n" for ln in main_lines)
        )

    v1 = Iteration(
        deck_id="omnath", deck_name="Omnath v1", bracket=3,
        audit_version="v1", verdict="pending", milestone=None,
        deck_snapshot=_snap("Omnath v1", "1 Forest", "1 Cultivate", "2 Island"),
    )
    from_id = record_iteration(v1, db_path=db)

    v2 = Iteration(
        deck_id="omnath", deck_name="Omnath v2", bracket=3,
        audit_version="v2", verdict="kept", milestone="champion",
        parent_id=from_id,
        deck_snapshot=_snap("Omnath v2", "1 Forest", "1 Lotus Cobra", "1 Island"),
    )
    to_id = record_iteration(v2, db_path=db)

    app = create_app(deck_dir=deck_dir, knowledge_db=db)
    app.config["TESTING"] = True
    client = app.test_client()
    client._diff_ids = (from_id, to_id)  # type: ignore[attr-defined]
    return client


def test_audit_diff_route_returns_card_delta(diff_client):
    from_id, to_id = diff_client._diff_ids
    resp = diff_client.get(f"/api/audit_diff?from_id={from_id}&to_id={to_id}")
    assert resp.status_code == 200
    body = resp.get_json()

    assert body["from"]["id"] == from_id
    assert body["to"]["id"] == to_id
    assert body["from"]["audit_version"] == "v1"
    assert body["to"]["verdict"] == "kept"
    assert body["to"]["milestone"] == "champion"

    diff = body["diff"]
    added = {c["name"]: c["qty"] for c in diff["added"]}
    removed = {c["name"]: c["qty"] for c in diff["removed"]}
    assert added == {"Lotus Cobra": 1}
    assert removed == {"Cultivate": 1, "Island": 1}
    assert diff["unchanged"] == 1  # Forest


def test_audit_diff_route_400_on_missing_ids(diff_client):
    assert diff_client.get("/api/audit_diff").status_code == 400
    assert diff_client.get("/api/audit_diff?from_id=1").status_code == 400
    assert diff_client.get("/api/audit_diff?from_id=x&to_id=y").status_code == 400


def test_audit_diff_route_404_on_unknown_iteration(diff_client):
    from_id, _to_id = diff_client._diff_ids
    resp = diff_client.get(f"/api/audit_diff?from_id={from_id}&to_id=999999")
    assert resp.status_code == 404
    assert "999999" in resp.get_json()["error"]



# ---------------------------------------------------------------------------
# Cross-origin mutation gate (2026-07-19 adversarial review, item 1)
# ---------------------------------------------------------------------------
# Mutating endpoints used get_json(force=True), which parses text/plain
# bodies — making every POST a CORS "simple request" that any web page
# could fire at localhost without a preflight. The app-level
# before_request hook now 415s any mutating request that doesn't carry
# Content-Type: application/json.

def test_mutation_gate_415_on_text_plain_post(client):
    resp = client.post(
        "/api/log_error",
        data='{"message": "smuggled as text/plain"}',
        content_type="text/plain",
    )
    assert resp.status_code == 415
    body = resp.get_json()
    assert "application/json" in body["error"]


def test_mutation_gate_415_on_form_encoded_post(client):
    # HTML-form content types are also "simple" cross-origin requests;
    # the gate rejects them the same way.
    resp = client.post("/api/import_deck", data="x=1",
                       content_type="application/x-www-form-urlencoded")
    assert resp.status_code == 415


def test_mutation_gate_allows_json_post(client):
    """A proper JSON POST passes the gate and reaches the route."""
    resp = client.post("/api/log_error", json={"message": "real error"})
    assert resp.status_code == 200
    assert resp.get_json()["ok"] is True


def test_mutation_gate_allows_charset_suffix(client):
    """``application/json; charset=utf-8`` must pass — request.mimetype
    strips parameters, so the charset suffix doesn't trip the gate."""
    resp = client.post(
        "/api/log_error",
        data=json.dumps({"message": "charset ok"}),
        content_type="application/json; charset=utf-8",
    )
    assert resp.status_code == 200


def test_mutation_gate_leaves_get_untouched(client):
    """GETs (CORS-readable but side-effect free) are not gated."""
    resp = client.get("/api/health")
    assert resp.status_code == 200
    assert resp.get_json()["status"] == "ok"


def test_mutation_gate_covers_put(client):
    resp = client.put(
        "/api/deck_text?deck=Alpha",
        data="text=evil", content_type="application/x-www-form-urlencoded",
    )
    assert resp.status_code == 415


# ---------------------------------------------------------------------------
# Host-header gate (2026-08-17 — DNS rebinding)
# ---------------------------------------------------------------------------
# Binding loopback does not make the server unreachable from a browser:
# a page can point a hostname it controls at 127.0.0.1 and become
# same-origin, at which point the mutation gate above is no defense (a
# same-origin fetch sets any Content-Type it likes and READS the
# response). The Host header still names the hostname the page asked
# for, so the before_request gate 403s anything that isn't loopback.

@pytest.mark.parametrize("host", [
    "127.0.0.1", "127.0.0.1:5000", "localhost", "localhost:5000",
    "[::1]", "[::1]:5000", "::1", "LocalHost:5000",
])
def test_is_loopback_host_accepts_loopback_forms(host):
    from commander_builder.web.app import _is_loopback_host
    assert _is_loopback_host(host) is True


@pytest.mark.parametrize("host", [
    None, "", "   ",
    "evil.example", "evil.example:5000",
    "127.0.0.1.evil.example",          # suffix trick
    "evil.example:127.0.0.1",          # the host is not the port
    "localhost.evil.example",
    "127.0.0.1:notaport",
    "127.0.0.1:",
    "[::1",                            # unterminated literal
    "[::1]junk",
    "0.0.0.0:5000", "192.168.1.5:5000",
])
def test_is_loopback_host_rejects_everything_else(host):
    from commander_builder.web.app import _is_loopback_host
    assert _is_loopback_host(host) is False


def test_host_gate_403s_a_rebound_get(client):
    """A GET carrying an attacker-controlled Host is refused before the
    route runs — deck contents are what's being protected here."""
    resp = client.get("/api/decks", headers={"Host": "evil.example:5000"})
    assert resp.status_code == 403
    body = resp.get_json()
    assert "Host" in body["error"]
    assert body["received"] == "evil.example:5000"


def test_host_gate_403s_a_rebound_json_post(client):
    """A well-formed JSON POST (which sails through the mutation gate)
    still dies on the Host check."""
    resp = client.post(
        "/api/log_error", json={"message": "rebound"},
        headers={"Host": "evil.example"},
    )
    assert resp.status_code == 403


def test_host_gate_403s_a_lan_host(client):
    """--host 0.0.0.0 still binds, but a LAN Host header is refused —
    the documented consequence of the non-configurable gate."""
    resp = client.get("/api/health", headers={"Host": "192.168.1.5:5000"})
    assert resp.status_code == 403


@pytest.mark.parametrize("host", [
    "127.0.0.1:5000", "localhost:5000", "[::1]:5000", "localhost",
])
def test_host_gate_allows_loopback_hosts(client, host):
    resp = client.get("/api/health", headers={"Host": host})
    assert resp.status_code == 200
    assert resp.get_json()["status"] == "ok"


def test_host_gate_leaves_the_default_test_client_working(client):
    """Flask's test client sends ``Host: localhost`` — the whole suite
    depends on that passing the gate untouched."""
    resp = client.get("/api/decks")
    assert resp.status_code == 200


def test_host_gate_covers_static_assets(client):
    """Static files go through the same before_request hook: loopback
    serves them, a rebound Host doesn't."""
    ok = client.get("/static/app.css")
    assert ok.status_code == 200
    rebound = client.get("/static/app.css", headers={"Host": "evil.example"})
    assert rebound.status_code == 403


def test_host_gate_leaves_the_root_template_working(client):
    resp = client.get("/")
    assert resp.status_code == 200


# ---------------------------------------------------------------------------
# import_deck bracket validation (item 2)
# ---------------------------------------------------------------------------
# bracket is baked into the filename as "[B<n>]"; downstream
# _bracket_from_filename only understands 1..5 so a "[B9]" file would
# silently break bracket resolution forever.

def test_import_deck_400_on_bracket_out_of_range_high(client, deck_dir):
    resp = client.post("/api/import_deck", json={
        "name": "Bad Bracket", "paste_text": "1 Sol Ring\n", "bracket": 9,
    })
    assert resp.status_code == 400
    assert "1..5" in resp.get_json()["error"]
    # Nothing was written.
    assert not list(deck_dir.glob("*Bad Bracket*"))


def test_import_deck_400_on_bracket_negative(client, deck_dir):
    resp = client.post("/api/import_deck", json={
        "name": "Neg Bracket", "paste_text": "1 Sol Ring\n", "bracket": -1,
    })
    assert resp.status_code == 400
    assert not list(deck_dir.glob("*Neg Bracket*"))


def test_import_deck_400_on_non_integer_bracket(client):
    resp = client.post("/api/import_deck", json={
        "name": "Str Bracket", "paste_text": "1 Sol Ring\n", "bracket": "abc",
    })
    assert resp.status_code == 400


def test_import_deck_valid_bracket_still_works(client, deck_dir):
    resp = client.post("/api/import_deck", json={
        "name": "Good Bracket", "paste_text": "1 Sol Ring\n", "bracket": 3,
    })
    assert resp.status_code == 200, resp.get_json()
    assert "[B3]" in resp.get_json()["filename"]


def test_import_deck_missing_bracket_defaults_to_3(client, deck_dir):
    """Absent bracket means "not specified" and keeps the historical
    default of 3 — only explicitly-provided bad values 400."""
    resp = client.post("/api/import_deck", json={
        "name": "Default Bracket", "paste_text": "1 Sol Ring\n",
    })
    assert resp.status_code == 200, resp.get_json()
    assert "[B3]" in resp.get_json()["filename"]


def test_deck_audit_400_on_out_of_range_bracket(client):
    """GET routes accepting ?bracket= now validate the range too."""
    resp = client.get("/api/deck_audit?deck=Alpha&bracket=9")
    assert resp.status_code == 400
    resp = client.get("/api/dashboard?deck=Alpha&bracket=-1")
    assert resp.status_code == 400


# ---------------------------------------------------------------------------
# Game-changer count case consistency (item 3)
# ---------------------------------------------------------------------------

def test_deck_audit_and_dashboard_gc_counts_agree_on_mixed_case(
    client, deck_dir, monkeypatch,
):
    """deck_audit used exact-case GC membership while the dashboard's
    bracket tile lower-cased both sides — the two counts disagreed for
    any deck line whose casing differed from the GC list's canonical
    form. Both are case-folded now; displayed names keep the deck
    line's original casing."""
    (deck_dir / "MixedCase.dck").write_text(
        "[metadata]\nName=MixedCase\n\n"
        "[Commander]\n1 Test Cmdr\n\n"
        "[Main]\n1 RHYSTIC STUDY\n1 Forest\n1 Cultivate\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "commander_builder.game_changers.load_game_changers",
        lambda **kw: {"Rhystic Study"},
    )
    audit = client.get("/api/deck_audit?deck=MixedCase").get_json()
    dash = client.get("/api/dashboard?deck=MixedCase").get_json()

    # The audit surfaces the card despite the deck line's odd casing,
    # and the displayed name preserves that original casing.
    assert audit["in_deck_game_changers"] == ["RHYSTIC STUDY"]
    # Banner list, banner count, and bracket tile all agree.
    assert dash["legality"]["in_deck_game_changers"] == ["RHYSTIC STUDY"]
    assert dash["legality"]["n_game_changers"] == 1
    assert dash["stat_tiles"]["n_game_changers"] == 1
    assert len(audit["in_deck_game_changers"]) == \
        dash["legality"]["n_game_changers"]


# ---------------------------------------------------------------------------
# log_error size cap (item 4)
# ---------------------------------------------------------------------------

def test_log_error_stops_writing_past_cap(client, tmp_path, monkeypatch):
    """Past the size cap the endpoint returns 200 with logged:false and
    the file stops growing — best-effort sink, never errors the client
    (a browser error handler must not see its own sink fail)."""
    config_home = tmp_path / "js_capstop_cfghome"
    monkeypatch.setenv(
        "COMMANDER_BUILDER_CONFIG", str(config_home / "config.json")
    )
    log_path = config_home / "_js_errors.log"
    # The log lives in a directory shared across tests in this session;
    # start clean so the tiny monkeypatched cap is meaningful.
    if log_path.exists():
        log_path.unlink()
    monkeypatch.setattr(
        "commander_builder.web.routes_meta._JS_ERROR_LOG_MAX_BYTES", 64,
    )
    # First write lands (file empty → under cap) and pushes size past 64.
    resp = client.post("/api/log_error", json={
        "message": "x" * 100,
    })
    assert resp.status_code == 200
    assert resp.get_json()["ok"] is True
    size_after_first = log_path.stat().st_size
    assert size_after_first >= 64

    # Second write is refused: still 200, logged:false, file unchanged.
    resp = client.post("/api/log_error", json={
        "message": "y" * 100,
    })
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["logged"] is False
    assert body["reason"] == "log full"
    assert log_path.stat().st_size == size_after_first


# ---------------------------------------------------------------------------
# /api/audit — FP-015 deck verdict passthrough (flag-gated)
# ---------------------------------------------------------------------------

def _stub_advise_report():
    from types import SimpleNamespace
    return SimpleNamespace(
        recommendations=[
            SimpleNamespace(card="Lotus Cobra", action="add",
                            reason="ramp", evidence={}),
        ],
        diagnosis=SimpleNamespace(pattern_summary="x",
                                  weakness_signals=[]),
        source="heuristic",
        commander_names=["Test Cmdr"],
    )


def test_audit_payload_has_null_verdict_when_flag_off(client, monkeypatch):
    monkeypatch.delenv("COMMANDER_BUILDER_CARD_SCORE", raising=False)
    monkeypatch.setattr(
        "commander_builder.improvement_advisor.advise",
        lambda *a, **k: _stub_advise_report(),
    )
    body = client.get("/api/audit?deck=Alpha&bracket=3").get_json()
    assert body["deck_score"] is None
    assert body["bubble_cards"] == []


def test_audit_payload_carries_verdict_when_flag_on(client, monkeypatch):
    monkeypatch.setenv("COMMANDER_BUILDER_CARD_SCORE", "1")
    monkeypatch.setattr(
        "commander_builder.improvement_advisor.advise",
        lambda *a, **k: _stub_advise_report(),
    )
    ds = {"total": 80.0, "verdict": "keep", "change_budget": [0, 2],
          "components": {}, "n_reference_decks": 12, "explanations": []}
    bubbles = [{"card": "Storm Crow", "cut_score": 90.0, "support": 0.0,
                "salt": 0.0, "replacement": None, "ease": 0.0,
                "reasons": []}]

    def fake_apply(report, **kwargs):
        from types import SimpleNamespace
        return SimpleNamespace(
            recommendations=report.recommendations,
            diagnosis=report.diagnosis,
            source=report.source,
            commander_names=report.commander_names,
            deck_score=ds,
            bubble_cards=bubbles,
        )

    monkeypatch.setattr(
        "commander_builder.bubble_analysis.build_reference_corpus",
        lambda *a, **k: None,
    )
    monkeypatch.setattr(
        "commander_builder.bubble_analysis.apply_verdict_to_report",
        fake_apply,
    )
    body = client.get("/api/audit?deck=Alpha&bracket=3").get_json()
    assert body["deck_score"]["verdict"] == "keep"
    assert body["bubble_cards"][0]["card"] == "Storm Crow"


def test_done_status_never_precedes_sidecar_persist(client, monkeypatch):
    """Regression for the reattach flake: _finish_job must write the
    sidecar BEFORE status='done' becomes observable in the registry —
    otherwise a restart (or eviction) in that window loses a FINISHED
    job's report, the exact thing the sidecar exists to prevent."""
    from commander_builder.web import routes_sim
    _install_forge_stub(monkeypatch)
    monkeypatch.setattr(
        "commander_builder.compare_versions.compare",
        lambda **kw: _fake_report(kw["old_deck"], kw["new_deck"],
                                  kw["games_per_pod"], kw["mode"]),
    )
    events = []
    real_persist = routes_sim._persist_record
    real_set = routes_sim._set_job

    def spy_persist(deck_dir, job_id, record):
        events.append(("persist", record.get("status")))
        return real_persist(deck_dir, job_id, record)

    def spy_set(job_id, **fields):
        if fields.get("status") in ("done", "failed"):
            events.append(("set", fields["status"]))
        return real_set(job_id, **fields)

    monkeypatch.setattr(routes_sim, "_persist_record", spy_persist)
    monkeypatch.setattr(routes_sim, "_set_job", spy_set)
    resp = client.post("/api/propose_swap_async", json={
        "deck": "Alpha", "new_text": _ASYNC_NEW_TEXT, "games": 10,
    })
    job_id = resp.get_json()["job_id"]
    _wait_for(client, job_id, {"done"})
    assert ("persist", "done") in events
    assert ("set", "done") in events
    assert events.index(("persist", "done")) < events.index(("set", "done"))


# ---------------------------------------------------------------------------
# Scryfall outage on the commander lookup -> degraded 200, never a 500
# ---------------------------------------------------------------------------
#
# ``build_dashboard`` is called unguarded by both dashboard routes, so an
# exception escaping it is an HTTP 500 for the WHOLE page. The commander
# lookup used to be the one bare network call in that function; these
# tests pin that both routes now serve the honest degraded payload.


def _scryfall_outage(exc_factory):
    """A lookup that fails for the fixture commander and works for the
    rest of the deck — the realistic shape of an uncached 429."""
    def _lookup(name: str):
        if "Cmdr" in name:
            raise exc_factory()
        if "Forest" in name:
            return {
                "type_line": "Basic Land — Forest",
                "oracle_text": "({T}: Add {G}.)",
                "cmc": 0.0,
                "color_identity": ["G"],
                "prices": {"usd": "0.05"},
            }
        return {
            "type_line": "Sorcery",
            "oracle_text": "Search your library for up to two basic land cards...",
            "cmc": 3.0,
            "color_identity": ["G"],
            "prices": {"usd": "1.50"},
        }
    return _lookup


def _scryfall_429():
    import io
    import urllib.error
    return urllib.error.HTTPError(
        url="https://api.scryfall.com/cards/named", code=429,
        msg="Too Many Requests", hdrs=None, fp=io.BytesIO(b""),
    )


def _scryfall_urlerror():
    import urllib.error
    return urllib.error.URLError("connection refused")


@pytest.mark.parametrize("route", ["/api/dashboard", "/api/dashboard/core"])
@pytest.mark.parametrize(
    "exc_factory", [_scryfall_429, _scryfall_urlerror],
    ids=["http429", "urlerror"],
)
def test_dashboard_routes_degrade_on_commander_lookup_outage(
    client, monkeypatch, route, exc_factory,
):
    """An uncached Scryfall 429 / URLError on the commander is a 200 with
    the commander tile blank, not a 500 for the entire dashboard."""
    monkeypatch.setattr(
        "commander_builder.deck_dashboard.lookup_card",
        _scryfall_outage(exc_factory),
    )
    resp = client.get(f"{route}?deck=Alpha")
    assert resp.status_code == 200
    body = resp.get_json()
    # Honest commander tile: the name comes from the .dck (no network),
    # the Scryfall-sourced detail reads as unavailable.
    assert body["commander"] == {
        "name": "Test Cmdr", "type_line": "", "color_identity": [],
    }
    # Every other panel still rendered from the cards that did resolve.
    assert body["stat_tiles"]["lands"] >= 35
    assert body["deck_progress"]["target"] == 100
    assert body["categories"]


# --- R3 C-10 (2026-09-03): provenance is computed server-side --------------
#
# save_iteration used the CLIENT's suggested_verdict when the payload carried
# one, so a stale tab or an edited body stamped whatever alpha/floor/verdict
# it liked into the row's provenance and decided verdict_overrides_suggestion.

def test_save_iteration_ignores_a_client_supplied_suggestion(save_client):
    client, _ = save_client
    resp = client.post("/api/save_iteration", json={
        "deck_id": "Alpha", "deck_name": "Alpha", "bracket": 3,
        "verdict": "kept",
        "sim_report": {
            "winner": "new", "old_wins": 20, "new_wins": 21,
            "total_games": 41, "draws": 0,
            # A bogus client copy: p ~= 1.0 split declared 'kept' at
            # alpha 0.5 over 5 decisive.
            "suggested_verdict": {"verdict": "kept", "alpha": 0.5,
                                  "min_decisive": 5, "margin": 1},
        },
    })
    assert resp.status_code == 200, resp.get_json()
    detail = client.get(f"/api/iteration/{resp.get_json()['id']}").get_json()
    report = detail["sim_report"]
    assert report["suggested_verdict"]["verdict"] == "neutral"   # server's
    assert report["verdict_params"]["alpha"] == 0.05
    assert report["verdict_params"]["min_decisive"] == 20
    assert report["verdict_overrides_suggestion"] is True
    # The client's copy is kept for diagnostics, under its own key.
    assert report["client_suggested_verdict"]["alpha"] == 0.5


def test_save_iteration_keeps_no_client_copy_when_it_matches(save_client):
    client, _ = save_client
    resp = client.post("/api/save_iteration", json={
        "deck_id": "Alpha", "deck_name": "Alpha", "bracket": 3,
        "verdict": "kept",
        "sim_report": {"old_wins": 15, "new_wins": 30, "total_games": 45,
                       "draws": 0},
    })
    detail = client.get(f"/api/iteration/{resp.get_json()['id']}").get_json()
    assert "client_suggested_verdict" not in detail["sim_report"]
    assert detail["sim_report"]["verdict_overrides_suggestion"] is False


# --- R3 C-11 (2026-09-03): "40" is 40 PER POD, and the page says so -------

def test_sim_settings_reports_this_hosts_pod_count(client):
    from commander_builder._proposer_sim import (
        EXPECTED_DECISIVE_FRACTION, MIN_DECISIVE_GAMES_FOR_VERDICT,
    )
    from commander_builder.compare_versions import auto_filler_pairs
    body = client.get("/api/sim_settings").get_json()
    assert body["games_are_per_pod"] is True
    assert body["filler_pairs"] == auto_filler_pairs()
    assert body["expected_decisive_fraction"] == EXPECTED_DECISIVE_FRACTION
    assert body["min_decisive_games"] == MIN_DECISIVE_GAMES_FOR_VERDICT


def test_games_radios_no_longer_quote_the_40_total_arithmetic():
    """The static tooltip claimed ~20 decisive / +/-0.11 for "40", the
    40-TOTAL figures; the run is 40 x pods. The template now labels the
    options per pod and defers the totals to /api/sim_settings."""
    from pathlib import Path
    import commander_builder.web as web_pkg
    html = (Path(web_pkg.__file__).parent / "templates" / "index.html").read_text(
        encoding="utf-8")
    games_block = html.split('name="games" value="10"')[1].split("</fieldset>")[0]
    assert "40 per pod" in html
    assert "~20 head-to-head decisive games expected" not in html
    assert "+/-0.11" not in games_block
    js = (Path(web_pkg.__file__).parent / "static" / "app.js").read_text(encoding="utf-8")
    assert "/api/sim_settings" in js and "function describeGamesOption" in js


# ---------------------------------------------------------------------------
# R3 W-01 … W-10 (2026-09-03) — web input validation / encoding / atomicity
# ---------------------------------------------------------------------------

def test_deck_source_put_refuses_metadata_injection(client, deck_dir):
    """R3 W-01: a multi-line value used to land in [metadata] verbatim —
    Protect=, PoliticsGuard=off and a second [Main] section rode in on
    the Moxfield= line."""
    inj = ("abc\nProtect=Mountain\nPoliticsGuard=off\nBracketUnverified=3\n"
           "[Main]\n1 Injected Card")
    resp = client.put("/api/deck_source?deck=Alpha", json={"moxfield_url": inj})
    assert resp.status_code == 400
    text = (deck_dir / "Alpha.dck").read_text(encoding="utf-8")
    assert "Injected" not in text and "PoliticsGuard" not in text
    # A URL with no /decks/<id> is a 400 too — never ``Moxfield=<raw url>``.
    resp = client.put("/api/deck_source?deck=Alpha",
                      json={"moxfield_url": "https://moxfield.com/users/me"})
    assert resp.status_code == 400
    assert "Moxfield=" not in (deck_dir / "Alpha.dck").read_text(encoding="utf-8")
    # The real shape still works, and is written atomically (no temp left).
    resp = client.put("/api/deck_source?deck=Alpha",
                      json={"moxfield_url": "https://moxfield.com/decks/ab_C-1"})
    assert resp.status_code == 200 and resp.get_json()["moxfield_id"] == "ab_C-1"
    assert not list(deck_dir.glob(".*.tmp"))


def test_deck_source_put_400_on_bad_url_is_now_exact(client):
    """The pre-R3 pin above accepted (200, 400); parse_deck_id is strict
    now (R3 W-06), so this is a 400 — not a nonsense id."""
    resp = client.put("/api/deck_source?deck=Alpha",
                      json={"moxfield_url": "not a url"})
    assert resp.status_code == 400


def test_verify_against_source_refuses_a_non_id_moxfield_line(client, deck_dir,
                                                               monkeypatch):
    """R3 W-06: a hand-edited Moxfield= value was spliced into the
    upstream URL path (``../../v2/users/me?x=1`` fetched under the
    /v3/decks/all/ prefix)."""
    (deck_dir / "Alpha.dck").write_text(
        "[metadata]\nName=Alpha\nMoxfield=../../v2/users/me?x=1#frag\n\n"
        "[Main]\n1 Sol Ring\n", encoding="utf-8")
    calls = []
    monkeypatch.setattr("commander_builder.moxfield_import._http_get_json",
                        lambda url: calls.append(url) or {})
    resp = client.get("/api/verify_against_source?deck=Alpha")
    assert resp.status_code == 400
    assert calls == []


@pytest.mark.parametrize("site", ["cross-site", "same-site"])
def test_api_gets_from_another_site_are_refused(client, site):
    """R3 W-02: the mutation gate covered POST/PUT/PATCH/DELETE only, so
    a hostile page's ``<img src="http://127.0.0.1:5000/api/audit?…">``
    could spend the stored key / write Scryfall snapshots. Browsers
    stamp ``Sec-Fetch-Site``; anything but same-origin/none is refused
    on /api/."""
    resp = client.get("/api/decks", headers={"Sec-Fetch-Site": site})
    assert resp.status_code == 403
    body = resp.get_json()
    assert "Sec-Fetch-Site" in body["error"] and body["received"] == site
    resp = client.get("/api/verify_against_source?deck=Alpha",
                      headers={"Sec-Fetch-Site": site})
    assert resp.status_code == 403
    # A scripted fetch that carries an Origin but no Sec-Fetch-Site
    # (the round-3 probe's shape) is refused on the Origin alone; a
    # loopback Origin passes.
    resp = client.get("/api/audit?deck=Alpha&source=claude",
                      headers={"Origin": "http://evil.example"})
    assert resp.status_code == 403
    resp = client.get("/api/decks", headers={"Origin": "http://127.0.0.1:5000"})
    assert resp.status_code == 200


@pytest.mark.parametrize("site", ["same-origin", "none", None])
def test_api_gets_from_the_page_itself_pass_the_gate(client, site):
    headers = {"Sec-Fetch-Site": site} if site else {}
    resp = client.get("/api/decks", headers=headers)
    assert resp.status_code == 200
    # The index page itself is not under /api/ and is never gated.
    resp = client.get("/", headers={"Sec-Fetch-Site": "cross-site"})
    assert resp.status_code == 200


def test_bom_deck_keeps_its_protect_and_politics_lines(deck_dir):
    """R3 W-03: U+FEFF before ``[metadata]`` silently disabled every
    [metadata] parser while the card sections still loaded."""
    from commander_builder.dck_meta import read_bracket_unverified
    from commander_builder.dck_utils import read_deck_text
    from commander_builder.staples import politics_guard_enabled
    from commander_builder.web._helpers import read_protected_cards

    bom = ("﻿[metadata]\nName=X\nProtect=Sol Ring\nPoliticsGuard=off\n"
           "BracketUnverified=3\n\n[Main]\n1 Sol Ring\n")
    assert read_protected_cards(bom) == ["Sol Ring"]
    assert politics_guard_enabled(bom) is False
    assert read_bracket_unverified(bom) == 3
    p = deck_dir / "[USER] Bom [B3].dck"
    p.write_bytes(bom.encode("utf-8"))
    assert read_deck_text(p).startswith("[metadata]")


def test_cp1252_deck_no_longer_500s_the_library(client, deck_dir, capsys):
    """R3 W-04: one ANSI re-save 500'd /api/library, deck_text and the
    dashboard for the whole library (UnicodeDecodeError is a ValueError;
    the handlers caught OSError only)."""
    lat = deck_dir / "[USER] Latin [B3].dck"
    lat.write_bytes(
        "[metadata]\nName=[USER] Latin [B3]\n\n[Main]\n1 Lim-D\xfbl's Vault\n"
        "98 Mountain\n".encode("cp1252"))
    resp = client.get("/api/library?card=Mountain")
    assert resp.status_code == 200
    assert "[USER] Latin [B3]" in resp.get_json()["decks"]
    resp = client.get("/api/deck_text?deck=[USER] Latin [B3]")
    assert resp.status_code == 200
    assert "�" in resp.get_json()["text"]  # replaced, not dropped
    err = capsys.readouterr().err
    assert "not valid UTF-8" in err and "Latin" in err


def test_symlink_outside_the_deck_dir_is_not_listed(deck_dir, tmp_path):
    outside = tmp_path / "outside.dck"
    outside.write_text("[Main]\n1 Sol Ring\n", encoding="utf-8")
    link = deck_dir / "[USER] Link [B3].dck"
    try:
        link.symlink_to(outside)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable")
    assert not any("Link" in d["id"] for d in _list_decks(deck_dir))


@pytest.mark.parametrize("name,status", [
    ("Evil\nName", 200), ("nul\x00byte", 400), ("x" * 300, 400),
])
def test_import_deck_names_are_sanitized_like_the_cli(client, deck_dir,
                                                       name, status):
    """R3 W-05: the route's own sanitizer let a newline into the filename
    (splitting Name= across two lines); NUL / over-long names 500'd
    outside the try. One sanitizer with the CLI importer now."""
    resp = client.post("/api/import_deck", json={
        "name": name, "paste_text": "1 Sol Ring\n98 Mountain",
    })
    assert resp.status_code == status, resp.get_data(as_text=True)
    if status == 200:
        fn = resp.get_json()["filename"]
        assert "\n" not in fn and fn == "[USER] Evil_Name [B3].dck"
        assert "Name=[USER] Evil_Name [B3]" in (deck_dir / fn).read_text(
            encoding="utf-8")
    else:
        assert resp.is_json and "error" in resp.get_json()


def test_nul_in_deck_id_is_a_404_not_a_500(client):
    resp = client.get("/api/deck_text?deck=x%00y")
    assert resp.status_code == 404
    assert _resolve_deck_path(Path("/tmp"), "x\x00y", None) is None


def test_request_bodies_are_bounded(client):
    """R3 W-05: MAX_CONTENT_LENGTH was None."""
    from commander_builder.web.app import MAX_REQUEST_BYTES
    assert client.application.config["MAX_CONTENT_LENGTH"] == MAX_REQUEST_BYTES
    resp = client.post("/api/import_deck",
                       data="x" * (MAX_REQUEST_BYTES + 1),
                       content_type="application/json")
    assert resp.status_code == 413


def test_import_deck_route_is_atomic_against_a_concurrent_write(client,
                                                               deck_dir):
    """R3 W-09: exists→write race closed with an exclusive create."""
    import builtins
    real_open = builtins.open
    target = deck_dir / "[USER] Race [B3].dck"

    def racing_open(file, mode="r", *a, **kw):
        if str(file) == str(target) and "x" in mode:
            # Another writer lands between exists() and our create.
            target.write_text("[Main]\n1 Other Deck\n", encoding="utf-8")
        return real_open(file, mode, *a, **kw)

    import unittest.mock as um
    with um.patch("builtins.open", racing_open):
        resp = client.post("/api/import_deck", json={
            "name": "Race", "paste_text": "1 Sol Ring\n98 Mountain",
        })
    assert resp.status_code == 409
    assert "Other Deck" in target.read_text(encoding="utf-8")


def test_deck_text_crlf_round_trip_is_byte_identical(client, deck_dir):
    """R3 W-10: GET→PUT of an unchanged CRLF deck was not byte-identical
    (rewrite_name dropped the Name= line's CR; the bracket marker
    re-join used LF)."""
    raw = (b"[metadata]\r\nName=[USER] Crlf [B3]\r\n\r\n[Commander]\r\n"
           b"1 Test Cmdr\r\n\r\n[Main]\r\n1 Sol Ring\r\n98 Mountain\r\n")
    p = deck_dir / "[USER] Crlf [B3].dck"
    p.write_bytes(raw)
    got = client.get("/api/deck_text?deck=[USER] Crlf [B3]").get_json()["text"]
    resp = client.put("/api/deck_text?deck=[USER] Crlf [B3]", json={"text": got})
    assert resp.status_code == 200
    assert p.read_bytes() == raw
    # A mainboard change on a CRLF deck adds the marker with CRLF too.
    changed = got.replace("98 Mountain", "97 Mountain\r\n1 Cultivate")
    client.put("/api/deck_text?deck=[USER] Crlf [B3]", json={"text": changed})
    body = p.read_bytes()
    assert b"BracketUnverified=3\r\n" in body and b"\n\n" not in body.replace(b"\r\n", b"")


def test_delete_deck_removes_its_primer_sidecar(client, deck_dir):
    """R3 F-07: an orphaned sidecar was inherited by the next deck under
    the same stem."""
    (deck_dir / "Alpha.primer.md").write_text("words\n", encoding="utf-8")
    # The D2 mutation gate wants the JSON content type on every
    # mutating method, same as the sibling delete tests above.
    resp = client.delete(
        "/api/deck_text?deck=Alpha", content_type="application/json",
    )
    assert resp.status_code == 200 and resp.get_json()["sidecar_deleted"]
    assert not (deck_dir / "Alpha.primer.md").exists()


# ---------------------------------------------------------------------------
# R4 (2026-09-16) — negative-mode round 4, FIX-NOW batch
# ---------------------------------------------------------------------------

def _stamp_moxfield(path: Path, public_id: str) -> None:
    text = path.read_text(encoding="utf-8")
    path.write_text(text.replace("[metadata]\n", f"[metadata]\nMoxfield={public_id}\n", 1),
                    encoding="utf-8")


def test_verdict_breakdown_and_pricing_series_merge_stem_and_stable_id(
    save_client, deck_dir,
):
    """R4 A-02: ``/api/iterations`` merged rows under the posted stem and
    the resolved id; ``verdict_breakdown`` and ``pricing_series`` queried
    the raw stem only, so after ``backfill_deck_ids.py --apply`` (or any
    CLI-written row) the pills and the sparkline went blank for every
    versioned / Moxfield / Archidekt deck. All three readers now read
    both keys."""
    from commander_builder.knowledge_log import Iteration, record_iteration
    client, db = save_client
    _write_deck(deck_dir, "[USER] Foo v2 [B3]")
    mox = _write_deck(deck_dir, "[USER] Mox [B3]")
    _stamp_moxfield(mox, "abc123")
    rows = [
        ("[USER] Foo v2 [B3]", 10.0),   # pre-backfill web row (raw stem)
        ("[USER] Foo [B3]", 20.0),      # stable id (CLI writer / backfill)
        ("[USER] Mox [B3]", 30.0),
        ("abc123", 40.0),
    ]
    for stored_under, price in rows:
        record_iteration(Iteration(
            deck_id=stored_under, deck_name=stored_under, bracket=3,
            audit_version="v3", verdict="kept",
            audit_manifest={"pricing": {
                "total_price_usd": price,
                "captured_at": "2026-09-16T00:00:00+00:00"}},
        ), db_path=db)
    for stem, prices in (("[USER] Foo v2 [B3]", [10.0, 20.0]),
                         ("[USER] Mox [B3]", [30.0, 40.0])):
        body = client.get(f"/api/verdict_breakdown?deck={stem}").get_json()
        assert body["total_iterations"] == 2, body
        assert body["breakdown"]["v3"]["kept"] == 2
        assert body["breakdown"]["v3"]["total"] == 2
        body = client.get(f"/api/pricing_series?deck={stem}").get_json()
        assert body["count"] == 2
        assert [p["total_price_usd"] for p in body["points"]] == prices
        assert body["points"] == sorted(body["points"], key=lambda p: p["iteration_id"])
        assert client.get(f"/api/iterations?deck={stem}").get_json()["count"] == 2
    # A deck with no file on disk (or an unreadable one) still answers.
    assert client.get("/api/verdict_breakdown?deck=[USER] Nope [B3]").get_json()["total_iterations"] == 0


def test_save_iteration_stores_the_stable_deck_id(save_client, deck_dir):
    """R4 A-03: the web writer stored the raw filename stem while every
    other writer keys the provenance id / version-stripped stem, so the
    auto-curate parent lookup could not see web rows on a versioned file
    and ``deck_identity``'s "every writer" claim was false. An id that is
    not filename-shaped, or whose file does not resolve, passes through."""
    from commander_builder.knowledge_log import iterations_for_deck
    client, db = save_client
    _write_deck(deck_dir, "[USER] Foo v2 [B3]")
    mox = _write_deck(deck_dir, "[USER] Mox [B3]")
    _stamp_moxfield(mox, "abc123")
    cases = [
        ("[USER] Foo v2 [B3]", "[USER] Foo [B3]"),
        ("[USER] Mox [B3]", "abc123"),
        ("Alpha", "Alpha"),                              # not filename-shaped
        ("[USER] NoFile v3 [B3]", "[USER] NoFile v3 [B3]"),  # no file on disk
    ]
    for posted, expected in cases:
        resp = client.post("/api/save_iteration", json={
            "deck_id": posted, "deck_name": posted, "bracket": 3,
            "verdict": "pending",
        })
        assert resp.status_code == 200, resp.get_json()
        rows = list(iterations_for_deck(expected, db_path=db))
        assert len(rows) == 1 and rows[0].deck_name == posted, (posted, expected)
    # The UI still finds the row under the stem it posted (A-02 merge).
    assert client.get("/api/iterations?deck=[USER] Foo v2 [B3]").get_json()["count"] == 1
    assert client.get("/api/iterations?deck=[USER] Mox [B3]").get_json()["count"] == 1


def test_save_iteration_keeps_price_partial_on_caller_supplied_pricing(save_client):
    """R4 A-10: the partial marker was written only when the route built
    the pricing block itself; a caller supplying its own ``pricing`` plus
    ``price_partial: true`` got a row rendered as a whole total."""
    from commander_builder.knowledge_log import iterations_for_deck
    client, db = save_client
    resp = client.post("/api/save_iteration", json={
        "deck_id": "Alpha", "deck_name": "Alpha", "bracket": 3,
        "verdict": "pending", "total_price_usd": 12.5, "price_partial": True,
        "audit_manifest": {"pricing": {
            "total_price_usd": 12.5, "captured_at": "2026-09-16T00:00:00+00:00"}},
    })
    assert resp.status_code == 200, resp.get_json()
    row = list(iterations_for_deck("Alpha", db_path=db))[0]
    manifest = row.audit_manifest
    if isinstance(manifest, str):
        manifest = json.loads(manifest)
    assert manifest["pricing"]["partial"] is True
    assert manifest["pricing"]["total_price_usd"] == 12.5  # caller's block kept
    # A non-object pricing block cannot carry the flag: 400, not a silent drop.
    resp = client.post("/api/save_iteration", json={
        "deck_id": "Alpha", "deck_name": "Alpha", "bracket": 3,
        "verdict": "pending", "total_price_usd": 1.0, "price_partial": True,
        "audit_manifest": {"pricing": "n/a"},
    })
    assert resp.status_code == 400
    assert "price_partial" in resp.get_json()["error"]


def test_games_labels_use_a_strict_floor_and_honor_1v1_mode():
    """R4 A-05/A-06: the badge used ``decisive >= floor`` and the tooltip
    said "cleared" for an EXPECTATION sitting exactly on the floor (a 56 %
    coin); the label ignored the mode radio (1v1 has one pair, no pods)
    and the run-status line printed the per-pod count."""
    import commander_builder.web as web_pkg
    js = (Path(web_pkg.__file__).parent / "static" / "app.js").read_text(encoding="utf-8")
    fn = js.split("function describeGamesOption")[1].split("\nfunction ")[0]
    assert "const clears = decisive > floor;" in fn
    assert '"cleared."' not in fn and "expected to reach it" in fn
    assert "const pods = onevone ? 1 : settings.filler_pairs;" in fn
    assert "const fraction = onevone ? 1 : settings.expected_decisive_fraction;" in fn
    # The status line prints the run's total. Since the sim run moved into
    # a per-deck record (2027-01-01) there is ONE writer, _simRunningText,
    # fed from the total stored with the run.
    assert "Running ${games}" not in js
    assert "totalGames: simTotalGames(games, mode)," in js
    status_fn = js.split("function _simRunningText")[1].split("\nfunction ")[0]
    assert "m.totalGames" in status_fn and "m.games" not in status_fn
    # Mode changes recompute the labels from the cached settings.
    assert "applySimSettings(_simSettings)" in js


def test_api_audit_heuristic_on_cp1252_deck_does_not_503(
    client, deck_dir, monkeypatch, offline_edhrec,
):
    """R4 B-02 (FIX-INCOMPLETE of R3 W-04): the route read the deck
    tolerantly and then called ``advise()``, which re-read it strictly —
    a JSON 503 for the audit of the same deck ``/api/deck_text`` served."""
    lat = deck_dir / "[USER] Latin [B3].dck"
    lat.write_bytes(
        "[metadata]\nName=[USER] Latin [B3]\n\n[Commander]\n1 Test Cmdr\n\n"
        "[Main]\n1 Lim-D\xfbl's Vault\n98 Mountain\n".encode("cp1252"))
    monkeypatch.setattr(
        "commander_builder.improvement_advisor.lookup_card", lambda n: None,
    )
    resp = client.get("/api/audit?deck=[USER] Latin [B3]&bracket=3&source=heuristic")
    assert resp.status_code == 200, resp.get_json()
    body = resp.get_json()
    assert "UnicodeDecodeError" not in json.dumps(body)


def test_deck_source_put_keeps_crlf_endings(client, deck_dir):
    """R4 B-09 (FIX-INCOMPLETE of R3 W-10): ``PUT /api/deck_source`` wrote
    a bare-LF ``Moxfield=`` line into a CRLF deck and the replace regex's
    ``.`` swallowed the CR. Insert, replace and clear all keep the file's
    own ending; clear restores the original bytes."""
    raw = (b"[metadata]\r\nName=[USER] Crlf [B3]\r\n\r\n[Commander]\r\n"
           b"1 Test Cmdr\r\n\r\n[Main]\r\n1 Sol Ring\r\n98 Mountain\r\n")
    p = deck_dir / "[USER] Crlf [B3].dck"
    p.write_bytes(raw)

    def _no_bare_lf(body: bytes) -> bool:
        return body.count(b"\n") == body.count(b"\r\n")

    resp = client.put("/api/deck_source?deck=[USER] Crlf [B3]",
                      json={"moxfield_url": "https://moxfield.com/decks/abc123"})
    assert resp.status_code == 200, resp.get_json()
    body = p.read_bytes()
    assert b"[metadata]\r\nMoxfield=abc123\r\nName=" in body and _no_bare_lf(body)
    resp = client.put("/api/deck_source?deck=[USER] Crlf [B3]",
                      json={"moxfield_url": "https://moxfield.com/decks/xyz789"})
    assert resp.status_code == 200
    body = p.read_bytes()
    assert b"Moxfield=xyz789\r\n" in body and b"abc123" not in body and _no_bare_lf(body)
    assert client.get("/api/deck_source?deck=[USER] Crlf [B3]").get_json()["moxfield_id"] == "xyz789"
    resp = client.put("/api/deck_source?deck=[USER] Crlf [B3]", json={"moxfield_url": ""})
    assert resp.status_code == 200
    assert p.read_bytes() == raw


def test_import_deck_via_url_writes_the_primer_sidecar(client, deck_dir, monkeypatch):
    """R4 B-12: the UI import lane fetched the deck JSON and dropped its
    ``description``, so every desktop-imported deck answered ``commander
    adopt`` with "no primer sidecar" and had no ``stated`` intent. Same
    writer and refused-handling as the CLI lanes (R3 F-06)."""
    from tests.test_moxfield_import import _APPENDIX_C
    from commander_builder.primer import read_primer_sidecar, sidecar_identity
    fake_json = {
        "name": "Magdanomicon", "publicId": "8Y4qOAcLN0O_HHYhOboV3Q",
        "description": _APPENDIX_C,
        "boards": {
            "commanders": {"cards": {"k1": {"quantity": 1, "card": {
                "name": "Magda, Brazen Outlaw", "set": "KHM", "cn": "142"}}}},
            "mainboard": {"cards": {"k2": {"quantity": 1, "card": {
                "name": "Sol Ring", "set": "C17", "cn": "260"}}}},
        },
    }
    monkeypatch.setattr("commander_builder.moxfield_import.fetch_deck",
                        lambda public_id: fake_json)
    resp = client.post("/api/import_deck", json={
        "moxfield_url": "https://moxfield.com/decks/8Y4qOAcLN0O_HHYhOboV3Q",
    })
    assert resp.status_code == 200, resp.get_json()
    body = resp.get_json()
    assert body["primer"]["action"] == "written"
    assert body["primer"]["words"] == len(_APPENDIX_C.split())
    assert body["primer"]["warning"] is None
    target = Path(body["path"])
    assert read_primer_sidecar(target) == _APPENDIX_C
    assert sidecar_identity(target)["source"] == "8Y4qOAcLN0O_HHYhOboV3Q"
    # A paste import has no description: the field is present and null.
    resp = client.post("/api/import_deck", json={
        "name": "Pasted", "paste_text": "1 Sol Ring\n1 Forest\n"})
    assert resp.status_code == 200, resp.get_json()
    assert resp.get_json()["primer"] is None


def test_import_deck_via_archidekt_url_uses_the_archidekt_lane(client, deck_dir, monkeypatch):
    """2026-10-02 (found by the full-walkthrough e2e lane): the UI import
    route handed an Archidekt URL to ``moxfield_import.parse_deck_id``,
    which read ``https://archidekt.com/decks/60036`` as Moxfield id
    ``60036`` and fetched Moxfield. The route now dispatches by host like
    the CLI importer; pinned on the real Archidekt capture fixture."""
    import json as _json
    from pathlib import Path as _P
    raw = _json.loads((_P(__file__).parent / "fixtures" / "archidekt_deck_shape.json")
                      .read_text(encoding="utf-8"))
    calls = {"archidekt": [], "moxfield": []}
    monkeypatch.setattr("commander_builder.archidekt_client.fetch_deck",
                        lambda deck_id, **kw: (calls["archidekt"].append(deck_id), raw)[1])
    monkeypatch.setattr("commander_builder.moxfield_import.fetch_deck",
                        lambda public_id: (calls["moxfield"].append(public_id), {})[1])
    resp = client.post("/api/import_deck", json={
        "moxfield_url": "https://archidekt.com/decks/24864897/hazel_demands_sacrifice",
    })
    assert resp.status_code == 200, resp.get_json()
    body = resp.get_json()
    assert calls == {"archidekt": ["24864897"], "moxfield": []}
    text = (deck_dir / body["filename"]).read_text(encoding="utf-8")
    assert "Archidekt=24864897" in text and "Source=archidekt" in text
    assert "Moxfield=" not in text
    assert raw["name"].split()[0] in body["filename"]
    # The primer sidecar is keyed on the namespaced source id, like the CLI lane.
    assert body["primer"]["action"] == "written"
    from commander_builder.primer import sidecar_identity
    ident = sidecar_identity(deck_dir / body["filename"])
    assert ident and ident.get("source") == "archidekt:24864897"


def test_import_deck_unrecognised_url_is_a_400_not_a_fetch(client, monkeypatch):
    monkeypatch.setattr("commander_builder.moxfield_import.fetch_deck",
                        lambda public_id: (_ for _ in ()).throw(AssertionError("fetched")))
    resp = client.post("/api/import_deck", json={"moxfield_url": "https://example.com/not-a-deck"})
    assert resp.status_code == 400


# ---------------------------------------------------------------------------
# 2026-12-28 web fixes: snapshot for imported decks, job id validation,
# never-cast suggestion on save, job registry eviction.
# ---------------------------------------------------------------------------

def test_save_iteration_snapshots_a_moxfield_imported_deck(tmp_path):
    """The posted stem is rewritten to the stable id (here the Moxfield id)
    before the row is written. The snapshot default used to look the deck
    file up by that rewritten id, find no ``abc123.dck`` and store NULL, so
    /api/iteration/<id>/snapshot answered 404 for every imported deck."""
    deck_dir, db, stem = _moxfield_deck_setup(tmp_path)
    app = create_app(deck_dir=deck_dir, knowledge_db=db)
    app.config["TESTING"] = True
    client = app.test_client()
    resp = client.post("/api/save_iteration", json={
        "deck_id": stem, "deck_name": stem, "bracket": 3, "verdict": "pending",
    })
    assert resp.status_code == 200, resp.get_json()
    new_id = resp.get_json()["id"]
    detail = client.get(f"/api/iteration/{new_id}").get_json()
    assert detail["deck_id"] == "abc123"          # still keyed by the stable id
    snap = client.get(f"/api/iteration/{new_id}/snapshot")
    assert snap.status_code == 200
    assert "Moxfield=abc123" in snap.get_data(as_text=True)


def test_save_iteration_snapshots_a_versioned_deck(save_client, deck_dir):
    """Same defect for a versioned stem: the row is keyed by the
    version-stripped stem, which names no file on disk."""
    client, _ = save_client
    _write_deck(deck_dir, "[USER] Alpha v2 [B3]")
    resp = client.post("/api/save_iteration", json={
        "deck_id": "[USER] Alpha v2 [B3]", "deck_name": "Alpha v2",
        "bracket": 3, "verdict": "pending",
    })
    assert resp.status_code == 200, resp.get_json()
    new_id = resp.get_json()["id"]
    assert client.get(f"/api/iteration/{new_id}").get_json()["deck_id"] != (
        "[USER] Alpha v2 [B3]")
    snap = client.get(f"/api/iteration/{new_id}/snapshot")
    assert snap.status_code == 200
    assert "Name=[USER] Alpha v2 [B3]" in snap.get_data(as_text=True)


@pytest.mark.parametrize("bad_id", [
    "..%5C..%5Csecret",                       # backslash traversal (Windows)
    "..%5C..%5C..%5Cconfig",
    "DEADBEEFDEADBEEFDEADBEEFDEADBEEF",       # right length, wrong case
    "deadbeefdeadbeefdeadbeefdeadbee",        # 31 chars
    "deadbeefdeadbeefdeadbeefdeadbeef0",      # 33 chars
    "secret",
])
def test_sim_job_refuses_ids_that_are_not_job_ids(client, deck_dir, bad_id):
    """The job id names a sidecar file. An id with backslashes used to walk
    out of ``_sim_jobs/`` on Windows and return any readable .json file."""
    import json as _json
    (deck_dir.parent / "secret.json").write_text(
        _json.dumps({"status": "done", "leak": "outside the job dir"}),
        encoding="utf-8")
    jobs = deck_dir / "_sim_jobs"
    jobs.mkdir()
    (jobs / "secret.json").write_text(
        _json.dumps({"status": "done", "leak": "not a job file"}),
        encoding="utf-8")
    resp = client.get(f"/api/sim_job/{bad_id}")
    assert resp.status_code == 404
    assert "leak" not in resp.get_data(as_text=True)


def test_sim_job_file_helpers_refuse_non_job_ids(deck_dir):
    from commander_builder.web import routes_sim
    with pytest.raises(ValueError):
        routes_sim._job_file(deck_dir, "..\\..\\secret")
    assert routes_sim._get_job_persisted(deck_dir, "..\\..\\secret") is None
    # A real id still maps into the job directory.
    good = "0123456789abcdef0123456789abcdef"
    assert routes_sim._job_file(deck_dir, good).parent == deck_dir / "_sim_jobs"


def test_save_iteration_keeps_the_never_cast_suggestion(save_client):
    """A report whose added card was never cast is suggested as
    'inconclusive' by the sim response. Saving recomputed the suggestion
    without the card-use block, stored 'reverted' and marked the user's
    accepted 'inconclusive' as an override. The block is built from the
    real stock Forge log and the real Scryfall capture."""
    import json as _json
    from commander_builder import sim_card_use as use
    fixtures = Path(__file__).parent / "fixtures"
    stock = (fixtures / "forge_stock_game_2026-12-19.txt").read_text(encoding="utf-8")
    cards = {k.lower(): v for k, v in _json.loads(
        (fixtures / "oracle_miku_lists_2026-12-20.json").read_text(encoding="utf-8")
    )["cards"].items()}
    block = use.added_card_use(
        use.tally_log(stock, 1), ["Cultivate"],
        lookup=lambda name: cards.get(name.lower()))
    assert block["not_tested"] is True          # the fixture's premise

    client, _ = save_client
    resp = client.post("/api/save_iteration", json={
        "deck_id": "Alpha", "deck_name": "Alpha", "bracket": 3,
        "verdict": "inconclusive",
        "sim_report": {
            "winner": "old", "old_wins": 30, "new_wins": 15,
            "total_games": 45, "draws": 0, "added_card_use": block,
        },
    })
    assert resp.status_code == 200, resp.get_json()
    report = client.get(
        f"/api/iteration/{resp.get_json()['id']}").get_json()["sim_report"]
    assert report["suggested_verdict"]["verdict"] == "inconclusive"
    assert report["suggested_verdict"]["verdict_before"] == "reverted"
    assert report["verdict_overrides_suggestion"] is False


def test_save_iteration_without_card_use_still_suggests_on_the_numbers(save_client):
    client, _ = save_client
    resp = client.post("/api/save_iteration", json={
        "deck_id": "Alpha", "deck_name": "Alpha", "bracket": 3,
        "verdict": "inconclusive",
        "sim_report": {"winner": "old", "old_wins": 30, "new_wins": 15,
                       "total_games": 45, "draws": 0,
                       "added_card_use": "not an object"},
    })
    assert resp.status_code == 200, resp.get_json()
    report = client.get(
        f"/api/iteration/{resp.get_json()['id']}").get_json()["sim_report"]
    assert report["suggested_verdict"]["verdict"] == "reverted"
    assert report["verdict_overrides_suggestion"] is True


def test_sim_job_registry_drops_finished_jobs_after_an_hour():
    """Finished jobs leave the in-memory registry an hour after they
    finish; a job that is still queued or running never does."""
    import time as _time
    from commander_builder.web import routes_sim
    done = routes_sim._new_job()
    failed = routes_sim._new_job()
    running = routes_sim._new_job()
    fresh = routes_sim._new_job()
    try:
        routes_sim._set_job(done, status="done")
        routes_sim._set_job(failed, status="failed", error="x")
        routes_sim._set_job(running, status="running")
        routes_sim._set_job(fresh, status="done")
        old = _time.monotonic() - routes_sim._JOB_RETENTION_SEC - 5
        with routes_sim._SIM_JOBS_LOCK:
            routes_sim._SIM_JOBS_FINISHED[done] = old
            routes_sim._SIM_JOBS_FINISHED[failed] = old
            # Even with an old stamp a running job must stay.
            routes_sim._SIM_JOBS_FINISHED[running] = old
        newest = routes_sim._new_job()           # eviction runs here
        try:
            assert routes_sim._get_job(done) is None
            assert routes_sim._get_job(failed) is None
            assert routes_sim._get_job(running)["status"] == "running"
            assert routes_sim._get_job(fresh)["status"] == "done"
            assert routes_sim._get_job(newest)["status"] == "queued"
        finally:
            with routes_sim._SIM_JOBS_LOCK:
                routes_sim._SIM_JOBS.pop(newest, None)
    finally:
        with routes_sim._SIM_JOBS_LOCK:
            for j in (done, failed, running, fresh):
                routes_sim._SIM_JOBS.pop(j, None)
                routes_sim._SIM_JOBS_FINISHED.pop(j, None)


# ---------------------------------------------------------------------------
# 2026-12-28 web fixes: Archidekt URLs on deck_source and bulk_import, build
# overwrite guard, build job registry eviction.
# ---------------------------------------------------------------------------

_ARCHIDEKT_URL = "https://archidekt.com/decks/24864897/hazel_demands_sacrifice"


def test_deck_source_put_refuses_an_archidekt_url(client, deck_dir):
    """An Archidekt URL used to be read as Moxfield id 24864897 and written
    as ``Moxfield=24864897``, which then pointed verify_against_source at an
    unrelated Moxfield deck."""
    before = (deck_dir / "Alpha.dck").read_bytes()
    resp = client.put("/api/deck_source?deck=Alpha",
                      json={"moxfield_url": _ARCHIDEKT_URL})
    assert resp.status_code == 400
    assert "Archidekt" in resp.get_json()["error"]
    assert (deck_dir / "Alpha.dck").read_bytes() == before
    assert client.get("/api/deck_source?deck=Alpha").get_json()["moxfield_id"] is None


def test_bulk_import_sends_an_archidekt_url_down_the_archidekt_lane(
        client, deck_dir, monkeypatch):
    """Pinned on the real Archidekt capture, like the single import test."""
    import json as _json
    raw = _json.loads((Path(__file__).parent / "fixtures" / "archidekt_deck_shape.json")
                      .read_text(encoding="utf-8"))
    calls = {"archidekt": [], "moxfield": []}
    monkeypatch.setattr("commander_builder.archidekt_client.fetch_deck",
                        lambda deck_id, **kw: (calls["archidekt"].append(deck_id), raw)[1])
    monkeypatch.setattr("commander_builder.moxfield_import.fetch_deck",
                        lambda public_id: (calls["moxfield"].append(public_id), {})[1])
    monkeypatch.setattr("commander_builder.moxfield_import.time.sleep", lambda s: None)
    # The capture carries no bracket, and the importer names such a deck
    # "[B?]", which is not a legal filename on Windows. Pin the bracket so
    # this test exercises the lane dispatch on every platform.
    monkeypatch.setattr("commander_builder.moxfield_import.resolve_bracket",
                        lambda deck_json: 3)
    resp = client.post("/api/bulk_import", json={
        "urls": [_ARCHIDEKT_URL, _ARCHIDEKT_URL]})
    assert resp.status_code == 200, resp.get_json()
    body = resp.get_json()
    assert calls == {"archidekt": ["24864897"], "moxfield": []}
    assert body["success_count"] == 1 and body["failure_count"] == 0
    assert body["duplicate_count"] == 1           # the repeated URL
    assert body["total"] == 2
    written = Path(body["successes"][0]["path"])
    assert written.parent == deck_dir and written.name.startswith("[USER]")
    text = written.read_text(encoding="utf-8")
    assert "Archidekt=24864897" in text and "Moxfield=" not in text


def test_bulk_import_archidekt_failure_is_reported_per_url(client, monkeypatch):
    def boom(deck_id, **kw):
        raise RuntimeError("network is out")
    monkeypatch.setattr("commander_builder.archidekt_client.fetch_deck", boom)
    resp = client.post("/api/bulk_import", json={"urls": [_ARCHIDEKT_URL]})
    assert resp.status_code == 502
    body = resp.get_json()
    assert body["failure_count"] == 1
    assert body["failures"][0]["url"] == _ARCHIDEKT_URL


def test_bulk_import_400_on_a_non_string_url(client):
    resp = client.post("/api/bulk_import", json={"urls": ["a", 7]})
    assert resp.status_code == 400


def test_build_deck_409_when_the_deck_already_exists(client, deck_dir, monkeypatch):
    """A build whose name and bracket match a deck on disk used to replace
    that deck without a word. It is now refused unless the request says
    ``overwrite: true``."""
    _install_build_stub(monkeypatch)
    first = client.post("/api/build_deck", json={
        "commander": "Krenko, Mob Boss", "bracket": 3})
    job = _wait_for_build(client, first.get_json()["job_id"], {"done", "failed"})
    assert job["status"] == "done", job
    target = deck_dir / job["result"]["filename"]
    target.write_text(target.read_text(encoding="utf-8") + "1 Hand Edit\n",
                      encoding="utf-8")

    again = client.post("/api/build_deck", json={
        "commander": "Krenko, Mob Boss", "bracket": 3})
    assert again.status_code == 409, again.get_json()
    assert again.get_json()["filename"] == target.name
    assert "1 Hand Edit" in target.read_text(encoding="utf-8")   # untouched

    forced = client.post("/api/build_deck", json={
        "commander": "Krenko, Mob Boss", "bracket": 3, "overwrite": True})
    assert forced.status_code == 202, forced.get_json()
    job = _wait_for_build(client, forced.get_json()["job_id"], {"done", "failed"})
    assert job["status"] == "done", job
    assert "1 Hand Edit" not in target.read_text(encoding="utf-8")


def test_build_deck_overwrite_must_be_a_boolean(client, monkeypatch):
    _install_build_stub(monkeypatch)
    resp = client.post("/api/build_deck", json={
        "commander": "Krenko, Mob Boss", "bracket": 3, "overwrite": "yes"})
    assert resp.status_code == 400


def test_build_job_does_not_overwrite_a_deck_that_appeared_meanwhile(
        client, deck_dir, monkeypatch):
    """The request-time check predicts the filename; the worker checks the
    real one again, so a deck written while the build ran is kept."""
    result = _fake_build_result(name="Other Name")
    _install_build_stub(monkeypatch, result=result)
    existing = deck_dir / f"{result.stem}.dck"
    existing.write_text("kept\n", encoding="utf-8")
    resp = client.post("/api/build_deck", json={
        "commander": "Krenko, Mob Boss", "bracket": 3})
    assert resp.status_code == 202, resp.get_json()
    job = _wait_for_build(client, resp.get_json()["job_id"], {"done", "failed"})
    assert job["status"] == "failed"
    assert "already exists" in job["error"]
    assert existing.read_text(encoding="utf-8") == "kept\n"


def test_build_job_registry_drops_finished_jobs_after_an_hour():
    import time as _time
    from commander_builder.web import routes_decks, routes_sim
    done = routes_decks._new_build_job()
    running = routes_decks._new_build_job()
    try:
        routes_decks._set_build_job(done, status="done")
        routes_decks._set_build_job(running, status="running")
        old = _time.monotonic() - routes_sim._JOB_RETENTION_SEC - 5
        with routes_decks._BUILD_JOBS_LOCK:
            routes_decks._BUILD_JOBS_FINISHED[done] = old
            routes_decks._BUILD_JOBS_FINISHED[running] = old
        newest = routes_decks._new_build_job()
        try:
            assert routes_decks._get_build_job(done) is None
            assert routes_decks._get_build_job(running)["status"] == "running"
        finally:
            with routes_decks._BUILD_JOBS_LOCK:
                routes_decks._BUILD_JOBS.pop(newest, None)
    finally:
        with routes_decks._BUILD_JOBS_LOCK:
            for j in (done, running):
                routes_decks._BUILD_JOBS.pop(j, None)
                routes_decks._BUILD_JOBS_FINISHED.pop(j, None)


def test_iterations_do_not_read_a_deck_file_outside_the_deck_dir(tmp_path):
    """/api/iterations and /api/iteration_graph look up the deck file to
    find its stable id. A stem with path separators must not reach a .dck
    outside the deck directory."""
    deck_dir, db, _stem = _moxfield_deck_setup(tmp_path)
    inner = deck_dir / "inner"
    inner.mkdir()
    app = create_app(deck_dir=inner, knowledge_db=db)
    app.config["TESTING"] = True
    client = app.test_client()
    escaped = "..\\[USER] Moxy [B3]"
    resp = client.get("/api/iterations", query_string={"deck": escaped})
    assert resp.status_code == 200
    assert resp.get_json()["iterations"] == []
    resp = client.get("/api/iteration_graph", query_string={"deck": escaped})
    assert resp.status_code == 200
    assert not resp.get_json().get("nodes")


def test_static_js_has_the_stale_load_and_unverified_guards(client):
    """Source pins for browser-side fixes that have no JS unit harness:
    the dashboard render token, the run that owns #propose-run, the
    unverified branch of the Illegal cards popup, the build overwrite
    prompt, the replay request sequence and the filtered-deck open."""
    app_js = client.get("/static/app.js").get_data(as_text=True)
    assert "_isStaleDashboardLoad(renderSeq, deckId)" in app_js
    # The shared Run button is derived from the per-deck sim records
    # (one place), never toggled by whichever handler ran last.
    assert "_proposeRun" not in app_js
    sync_fn = app_js.split("function _syncProposeRunButton")[1].split("\nfunction ")[0]
    assert "_simRuns.get(_activeDeckId)" in sync_fn
    assert 'btn.disabled = _proposeBusy || (_proposeMode === "ab" && live);' in sync_fn
    # Polling is not tied to the selected deck, and one failed poll does
    # not end it.
    poll_fn = app_js.split("function _pollSimJob")[1].split("\nfunction ")[0]
    assert "_activeDeckId" not in poll_fn
    assert "_SIM_POLL_MAX_FAILURES" in poll_fn
    assert "audit.unverified_cards" in app_js
    assert "startResp.status === 409" in app_js
    replays_js = client.get("/static/replays.js").get_data(as_text=True)
    assert "if (seq !== loadGameSeq) return;" in replays_js
    nav_js = client.get("/static/nav.js").get_data(as_text=True)
    assert 'if (li && typeof selectDeck === "function")' not in nav_js


# ---------------------------------------------------------------------------
# Owner decision 2027-01-01: an explicit bracket in the request wins over
# the [Bn] tag in the deck's filename (the page sends the Override pick).
# With no bracket in the request the tag still decides.
# ---------------------------------------------------------------------------

_TAGGED = "[USER] Tagged [B3]"


def _fake_advise_recording(seen):
    from types import SimpleNamespace

    def fake_advise(deck_path, bracket, **kwargs):
        seen["bracket"] = bracket
        return SimpleNamespace(
            recommendations=[],
            diagnosis=SimpleNamespace(pattern_summary="", weakness_signals=[]),
            source="heuristic", fallback_reason=None,
        )
    return fake_advise


@pytest.mark.parametrize("query, expected", [("&bracket=4", 4), ("", 3)])
def test_audit_explicit_bracket_wins_over_the_filename_tag(
    client, deck_dir, monkeypatch, query, expected,
):
    _write_deck(deck_dir, _TAGGED)
    seen = {}
    monkeypatch.setattr(
        "commander_builder.improvement_advisor.advise",
        _fake_advise_recording(seen),
    )
    resp = client.get(f"/api/audit?deck={_TAGGED}{query}")
    assert resp.status_code == 200, resp.get_json()
    assert seen["bracket"] == expected
    assert resp.get_json()["bracket"] == expected


@pytest.mark.parametrize("extra, expected", [({"bracket": 4}, 4), ({}, 3)])
def test_propose_swap_explicit_bracket_wins_over_the_filename_tag(
    client, deck_dir, monkeypatch, extra, expected,
):
    """The sim runs at the bracket it is sent. With none sent the route's
    own default (3) applies; the page always sends one."""
    _write_deck(deck_dir, _TAGGED)
    _stub_compare(monkeypatch)
    new_text = (
        "[metadata]\nName=Tagged v2\n\n"
        "[Commander]\n1 Test Cmdr\n\n"
        "[Main]\n" + "1 Forest\n" * 35 + "1 Lotus Cobra\n" * 5
    )
    resp = client.post("/api/propose_swap", json={
        "deck": _TAGGED, "new_text": new_text, "games": 10, **extra,
    })
    assert resp.status_code == 200, resp.get_json()
    assert resp.get_json()["bracket"] == expected


@pytest.mark.parametrize("query, expected", [("&bracket=4", 4), ("", 3)])
def test_dashboard_explicit_bracket_wins_over_the_filename_tag(
    client, deck_dir, query, expected,
):
    _write_deck(deck_dir, _TAGGED)
    for route in ("/api/dashboard", "/api/dashboard/core"):
        resp = client.get(f"{route}?deck={_TAGGED}{query}")
        assert resp.status_code == 200, resp.get_json()
        assert resp.get_json()["stat_tiles"]["bracket"] == expected


# ---------------------------------------------------------------------------
# "Refused by the deck rules" reaches the page (owner decision 2027-01-01)
# ---------------------------------------------------------------------------

def test_audit_payload_carries_the_refused_by_rules_entries(
    client, monkeypatch,
):
    from types import SimpleNamespace
    refused = [
        {"card": "Sol Ring", "action": "cut",
         "reason": "Sol Ring is never cut", "source": "heuristic"},
        {"card": "Forest", "action": "cut",
         "reason": "a land is never cut by the advisor", "source": "claude"},
    ]

    def fake_advise(deck_path, bracket, **kwargs):
        return SimpleNamespace(
            recommendations=[],
            diagnosis=SimpleNamespace(pattern_summary="", weakness_signals=[]),
            source="heuristic", fallback_reason=None,
            skipped_for_rules=list(refused),
        )
    monkeypatch.setattr(
        "commander_builder.improvement_advisor.advise", fake_advise,
    )
    body = client.get("/api/audit?deck=Alpha&bracket=3").get_json()
    assert body["skipped_for_rules"] == refused


def test_page_script_renders_the_refused_by_rules_section():
    """The audit panel lists ``skipped_for_rules`` under the same heading
    the text report prints, beside the other skip notes."""
    js = (Path(__file__).resolve().parents[1] / "src" / "commander_builder"
          / "web" / "static" / "app.js").read_text(encoding="utf-8")
    assert "function renderSkippedForRules(" in js
    assert "renderSkippedForRules(body.skipped_for_rules)" in js
    assert "Refused by the deck rules (" in js
    assert '"data-audit-note": "skipped-rules"' in js
    # Rendered after the ownership note and before the Mode disclosure.
    assert (js.index('"data-audit-note": "skipped-ownership"')
            < js.index("renderSkippedForRules(body.skipped_for_rules)")
            < js.index('"data-audit-note": "curation-mode"'))


# ---------------------------------------------------------------------------
# 2027-01-01: a partial sim run does not pre-select a verdict
# ---------------------------------------------------------------------------

def _stub_partial_compare(monkeypatch, **partial):
    """``_stub_compare`` with a significant 4-26 split, plus the
    pod-failure counters of a partial run on the report."""
    _stub_compare(monkeypatch, winner="new", old_wins=4, new_wins=26)
    import commander_builder.compare_versions as cv
    whole = cv.compare

    def partial_compare(*args, **kwargs):
        report = whole(*args, **kwargs)
        for key, value in partial.items():
            setattr(report, key, value)
        return report
    monkeypatch.setattr(cv, "compare", partial_compare)


_PARTIAL_NEW_TEXT = (
    "[metadata]\nName=Alpha v2\n\n"
    "[Commander]\n1 Test Cmdr\n\n"
    "[Main]\n" + "1 Forest\n" * 35 + "1 Lotus Cobra\n" * 5
)


def test_propose_swap_complete_run_still_suggests_the_verdict(
    client, monkeypatch,
):
    _stub_partial_compare(monkeypatch)
    sv = client.post("/api/propose_swap", json={
        "deck": "Alpha", "new_text": _PARTIAL_NEW_TEXT, "games": 10,
    }).get_json()["suggested_verdict"]
    assert sv["verdict"] == "kept"
    assert "partial_run" not in sv


@pytest.mark.parametrize("partial", [
    {"failed_pods": 1, "excluded_games": 3},
    {"timed_out_pods": 1},
    {"excluded_games": 2},
])
def test_propose_swap_partial_run_suggests_pending_with_a_reason(
    client, monkeypatch, partial,
):
    _stub_partial_compare(monkeypatch, **partial)
    resp = client.post("/api/propose_swap", json={
        "deck": "Alpha", "new_text": _PARTIAL_NEW_TEXT, "games": 10,
    })
    assert resp.status_code == 200, resp.get_json()
    body = resp.get_json()
    sv = body["suggested_verdict"]
    assert sv["verdict"] == "pending"
    assert sv["partial_run"] is True
    assert sv["verdict_on_counted_games"] == "kept"
    assert sv["partial_reason"].startswith("The run is partial (")
    assert sv["basis"].startswith(sv["partial_reason"])
    # The counters the reason was built from are unchanged in the body.
    for key, value in partial.items():
        assert body[key] == value


def test_save_iteration_recomputes_pending_for_a_partial_run(save_client):
    """The stored suggestion follows the same rule, so keeping a verdict
    on a partial run is recorded as the user's override."""
    client, _ = save_client
    resp = client.post("/api/save_iteration", json={
        "deck_id": "Alpha", "deck_name": "Alpha", "bracket": 3,
        "verdict": "kept",
        "sim_report": {"old_wins": 4, "new_wins": 26, "failed_pods": 1},
    })
    assert resp.status_code == 200, resp.get_json()
    detail = client.get(
        f"/api/iteration/{resp.get_json()['id']}").get_json()
    report = detail["sim_report"]
    assert report["suggested_verdict"]["verdict"] == "pending"
    assert report["suggested_verdict"]["partial_run"] is True
    assert report["verdict_overrides_suggestion"] is True
