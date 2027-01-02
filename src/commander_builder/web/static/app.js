// FP-006 minimal dashboard renderer.
// Fetches /api/decks, /api/dashboard, /api/iterations and renders the
// seven panels described in deck_dashboard.build_dashboard.

const $ = (id) => document.getElementById(id);

// JS error collector — POSTs uncaught errors to /api/log_error so
// silent failures (TDZ ReferenceError, async network errors, etc.)
// land in a server-side log the user can grep / paste into chat.
// Borrowed from prior session: the "Run A/B did nothing" bug was
// exactly this category and took a code dive to find.
function _reportJsError(kind, message, stack) {
  try {
    fetch("/api/log_error", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        kind,
        message: String(message || ""),
        stack: String(stack || ""),
        url: location.href,
        user_agent: navigator.userAgent,
      }),
      keepalive: true,        // survives page-unload
    }).then((r) => r.ok && r.json()).then((j) => {
      if (j && j.ref) {
        // Stash the ref token where a future devtools session can find
        // it. Don't alert() — that's user-hostile.
        window.__lastJsErrorRef = j.ref;
        console.warn("[js-error reported, ref=" + j.ref + "]");
      }
    }).catch(() => { /* never let the reporter itself raise */ });
  } catch (_e) { /* silent fail */ }
}

window.addEventListener("error", (e) => {
  _reportJsError("error", e.message, (e.error && e.error.stack) || "");
});
window.addEventListener("unhandledrejection", (e) => {
  const reason = e.reason || {};
  _reportJsError(
    "unhandledrejection",
    reason.message || String(e.reason),
    reason.stack || "",
  );
});

async function fetchJSON(url) {
  const r = await fetch(url);
  if (!r.ok) throw new Error(`${url} -> ${r.status}`);
  return r.json();
}

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") node.className = v;
    // NOTE: deliberately no innerHTML escape hatch here — server/API
    // data must flow through createTextNode/textContent. If a call
    // site truly needs raw HTML, assign innerHTML explicitly there
    // with a comment explaining why it is safe.
    else node.setAttribute(k, v);
  }
  for (const c of children) {
    if (c == null) continue;
    node.appendChild(typeof c === "string" ? document.createTextNode(c) : c);
  }
  return node;
}

// Replace a container's contents with a single <p class="…">message</p>.
//
// 2026-08-20: the five error paths that used this shape wrote
// `node.innerHTML = \`<p class="muted">… ${e.message}</p>\``, interpolating
// a caught Error's message straight into markup — the only sites in this
// file that contradicted el()'s "server/API data must flow through
// textContent" note above. Exploitability today is ~nil (fetchJSON throws
// `${url} -> ${status}` with encodeURIComponent'd ids, or a browser-
// generated network error), but that is a property of the CURRENT error
// shape: the day one of these renders `body.error` — which carries card
// names straight from user-editable deck text — the markup hole opens
// with no code change at the call site. One helper so the safe shape is
// also the short one.
function setMessage(node, className, text) {
  if (!node) return;
  node.textContent = "";
  node.appendChild(el("p", { class: className }, text));
}

// "1 deck" / "2 decks": one helper so a count never reads "1 decks".
function countNoun(n, singular, plural) {
  return `${n} ${Number(n) === 1 ? singular : (plural || singular + "s")}`;
}

// The health badge doubles as the toast line (flashStatus). The health
// text is kept here so a toast can always restore the CURRENT health
// text, and a health refresh that lands while a toast is showing does
// not overwrite the toast.
let _healthBaseText = "";
let _healthBaseTitle = "";
let _toastTimer = null;
const _TOAST_MS = 4000;

function _setHealthBadge(text, title) {
  _healthBaseText = text;
  _healthBaseTitle = title || "";
  const badge = $("health-badge");
  if (!badge || _toastTimer) return;
  badge.textContent = text;
  badge.title = _healthBaseTitle;
}

async function loadHealth() {
  try {
    const h = await fetchJSON("/api/health");
    let txt = `${h.status} - ${countNoun(h.deck_count, "deck")}`;
    // Append Forge jar version + age. Best-effort — never block the
    // health badge if the version probe fails.
    let forgeIsStale = false;
    try {
      const fv = await fetchJSON("/api/forge_version");
      if (fv && fv.version) {
        const age = (fv.age_days != null)
          ? `${fv.age_days}d`
          : "age unknown";
        txt += ` - Forge ${fv.version} (${age})`;
        if (fv.is_stale) {
          txt += " !";
          forgeIsStale = true;
        }
      } else if (fv) {
        txt += ` - no Forge jar found !`;
        forgeIsStale = true;
      }
    } catch (_e) { /* ignore */ }
    // Append correlation summary if the harness has produced rows.
    try {
      const c = await fetchJSON("/api/correlation_summary");
      if (c && c.rows > 0) {
        txt += ` - forge_py ${(c.agreement_rate * 100).toFixed(0)}% agree (${c.rows})`;
      } else if (c && c.enabled) {
        txt += ` - correlation: collecting`;
      }
    } catch (_e) { /* ignore */ }
    _setHealthBadge(txt, forgeIsStale
      ? "Forge install is stale - consider updating from "
        + "github.com/Card-Forge/forge/releases"
      : "");
  } catch (e) {
    _setHealthBadge("API unreachable", "");
  }
}

// --- Deck sidebar: filter / type / sort -------------------------------
// A real install carries a few hundred decks and the sidebar used to
// render every one of them as a flat alphabetical <li> list with no way
// to find anything. The full list is fetched ONCE into `_allDecks` and
// every control below re-renders from that array — filtering costs no
// requests, so it can be as responsive as typing.
//
// Deliberately NOT persisted across reloads: a remembered filter that
// hides the deck you are looking for is worse than no filter at all.
let _allDecks = [];
let _deckFilterText = "";
let _deckTypeFilter = "all";
let _deckSort = "name";
let _deckFilterTimer = null;

const _DECK_FILTER_DEBOUNCE_MS = 150;

// Deck type ordering for the "type" sort — the decks you actively
// iterate on first, filler last.
const _DECK_TYPE_ORDER = { user: 0, premade: 1, pool: 2 };

function _deckBracket(d) {
  // Declared bracket from the filename's [Bn] tag. Unbracketed decks
  // sort last (99) rather than first, so "sort by bracket" surfaces the
  // decks that actually declared one.
  const m = String(d.id || "").match(/\[B(\d)\]/);
  return m ? parseInt(m[1], 10) : 99;
}

function _filteredDecks() {
  const needle = _deckFilterText.trim().toLowerCase();
  const rows = _allDecks.filter((d) => {
    if (_deckTypeFilter !== "all" && d.type !== _deckTypeFilter) return false;
    if (!needle) return true;
    // Substring match on the DISPLAY name (what the row shows). The id
    // is also matched so a user who types "[B4]" — visible in the name
    // only for some decks — still finds their deck.
    return String(d.name || "").toLowerCase().includes(needle)
      || String(d.id || "").toLowerCase().includes(needle);
  });
  const byName = (a, b) =>
    String(a.name || "").localeCompare(String(b.name || ""),
      undefined, { sensitivity: "base" });
  if (_deckSort === "bracket") {
    rows.sort((a, b) => (_deckBracket(a) - _deckBracket(b)) || byName(a, b));
  } else if (_deckSort === "type") {
    rows.sort((a, b) =>
      ((_DECK_TYPE_ORDER[a.type] ?? 9) - (_DECK_TYPE_ORDER[b.type] ?? 9))
      || byName(a, b));
  } else {
    rows.sort(byName);
  }
  return rows;
}

function renderDeckList() {
  const list = $("deck-list");
  if (!list) return;
  list.innerHTML = "";
  const rows = _filteredDecks();
  const count = $("deck-filter-count");
  if (count) {
    // Live region: keyboard/screen-reader users get told the list
    // changed size, which is otherwise a purely visual event.
    count.textContent = _allDecks.length
      ? (rows.length === _allDecks.length
          ? countNoun(_allDecks.length, "deck")
          : `${rows.length} of ${countNoun(_allDecks.length, "deck")}`)
      : "";
  }
  if (!_allDecks.length) {
    list.appendChild(el("li", { class: "muted" }, "No decks found."));
    return;
  }
  if (!rows.length) {
    list.appendChild(el("li", { class: "muted" }, "No decks match that filter."));
    return;
  }
  for (const d of rows) {
    // tabindex/role/keydown: deck rows are the app's primary nav but
    // were click-only <li>s — invisible to keyboard users (WCAG 2.1.1).
    const li = el("li", {
      "data-id": d.id,
      "data-type": d.type || "",
      tabindex: "0",
      role: "button",
    }, d.name);
    // Re-rendering must not lose the selection: the active deck keeps
    // its highlight AND its aria-current when it survives the filter.
    if (_activeDeckId && d.id === _activeDeckId) {
      li.classList.add("active");
      li.setAttribute("aria-current", "true");
    }
    li.addEventListener("click", () => selectDeck(d.id, li));
    li.addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        selectDeck(d.id, li);
      }
    });
    list.appendChild(li);
  }
}

function wireDeckFilters() {
  const input = $("deck-filter-input");
  if (input) {
    input.addEventListener("input", () => {
      // Debounced: re-rendering a few hundred rows on every keystroke
      // makes fast typing feel laggy.
      if (_deckFilterTimer) clearTimeout(_deckFilterTimer);
      _deckFilterTimer = setTimeout(() => {
        _deckFilterTimer = null;
        _deckFilterText = input.value;
        renderDeckList();
      }, _DECK_FILTER_DEBOUNCE_MS);
    });
    input.addEventListener("keydown", (e) => {
      if (e.key !== "Escape") return;
      // Escape clears the filter (and cancels any pending debounce) —
      // stopPropagation so it doesn't also reach a document-level
      // handler that would close a drawer/modal.
      e.stopPropagation();
      if (_deckFilterTimer) {
        clearTimeout(_deckFilterTimer);
        _deckFilterTimer = null;
      }
      input.value = "";
      _deckFilterText = "";
      renderDeckList();
    });
  }
  const typeWrap = document.querySelector(".deck-type-filter");
  if (typeWrap) {
    typeWrap.addEventListener("click", (e) => {
      const btn = e.target.closest ? e.target.closest(".deck-type-btn") : null;
      if (!btn) return;
      _deckTypeFilter = btn.dataset.type || "all";
      // aria-pressed mirrors the .active class so the segmented control
      // announces which segment is chosen (WCAG 4.1.2).
      typeWrap.querySelectorAll(".deck-type-btn").forEach((b) => {
        const on = b === btn;
        b.classList.toggle("active", on);
        b.setAttribute("aria-pressed", on ? "true" : "false");
      });
      renderDeckList();
    });
  }
  const sort = $("deck-sort-select");
  if (sort) {
    sort.addEventListener("change", () => {
      _deckSort = sort.value || "name";
      renderDeckList();
    });
  }
}

async function loadDecks() {
  const list = $("deck-list");
  list.innerHTML = "";
  try {
    // ``all=1`` so the Pool segment has something to show. The type
    // filter — not the request — is what narrows the list now.
    const { decks } = await fetchJSON("/api/decks?all=1");
    _allDecks = decks || [];
    renderDeckList();
  } catch (e) {
    _allDecks = [];
    list.innerHTML = "";
    list.appendChild(el("li", { class: "muted" }, "Error: " + e.message));
  }
}

// Move the sidebar selection to `li`, or — when the caller doesn't hold
// the row — to whichever row carries `deckId`.
//
// The no-row case is NOT "clear the selection" (2026-08-20). Callers pass
// null when a querySelector missed, which happens routinely: the Edit-deck
// save path re-selects the deck it just wrote, and when the sidebar filter
// hides that deck its row simply isn't in the DOM. The old code cleared
// .active / aria-current from every row on the way past, so a save while
// the sidebar was filtered left NOTHING selected even though the dashboard
// kept showing that very deck — the highlight lied about which deck was
// open, and screen readers lost aria-current entirely. Matching by id
// first recovers the row whenever it exists; when it genuinely isn't
// rendered we keep the current highlight rather than blanking a selection
// the user still has.
function highlight(li, deckId) {
  const rows = document.querySelectorAll(".deck-list li");
  let target = li;
  if (!target && deckId != null) {
    // dataset comparison rather than an attribute selector: deck ids are
    // filenames and may carry quotes/backslashes that would need escaping.
    for (const n of rows) {
      if (n.dataset.id === deckId) { target = n; break; }
    }
  }
  if (!target) return;
  rows.forEach((n) => {
    n.classList.remove("active");
    n.removeAttribute("aria-current");
  });
  target.classList.add("active");
  // Mirror the .active highlight for screen readers (WCAG 1.4.1 —
  // the selected deck was conveyed by background color alone).
  target.setAttribute("aria-current", "true");
}

// --- Mobile sidebar drawer -------------------------------------------
// A single `drawer-open` class on <body> drives the CSS slide-in
// (mirrors the .active class-toggle pattern used for the rail buttons).
// All drawer styling lives behind the <=768px media query in app.css,
// so on desktop these toggles are inert: the hamburger + scrim are
// display:none and the sidebar/rail keep their grid positions.
// Focus management (WCAG 2.4.3): opening the drawer moves focus into
// it; closing returns focus to the hamburger. Both are gated on the
// hamburger actually being visible (offsetParent non-null — i.e. the
// <=768px layout) so the desktop code path, where closeDrawer() runs
// on every deck select, never steals focus.
function _drawerToggleVisible() {
  const t = document.getElementById("btn-drawer-toggle");
  return !!(t && t.offsetParent !== null);
}
function openDrawer() {
  document.body.classList.add("drawer-open");
  const t = document.getElementById("btn-drawer-toggle");
  if (t) t.setAttribute("aria-expanded", "true");
  if (_drawerToggleVisible()) {
    const first = document.querySelector("#left-rail .rail-btn.active")
      || document.querySelector("#left-rail .rail-btn")
      || document.getElementById("sidebar-panel");
    if (first && first.focus) first.focus();
  }
}
function closeDrawer() {
  const wasOpen = document.body.classList.contains("drawer-open");
  document.body.classList.remove("drawer-open");
  const t = document.getElementById("btn-drawer-toggle");
  if (t) t.setAttribute("aria-expanded", "false");
  // Return focus to the hamburger only when the drawer was really open
  // in the mobile layout and focus is stranded inside the now-hidden
  // drawer (or fell to <body>). A deck select that moved focus into
  // the dashboard keeps it.
  if (wasOpen && t && _drawerToggleVisible()) {
    const active = document.activeElement;
    const stranded = !active || active === document.body
      || !!(active.closest
            && (active.closest("#sidebar-panel") || active.closest("#left-rail")));
    if (stranded) t.focus();
  }
}
function toggleDrawer() {
  if (document.body.classList.contains("drawer-open")) closeDrawer();
  else openDrawer();
}

// --- Modal focus management ------------------------------------------
// The three custom .modal-backdrop overlays (add-deck / alert /
// propose) are plain divs, so unlike the native <dialog> settings
// panel they get no focus handling for free. showModal/hideModal
// centralize the hidden-flag flips that used to be inline so that:
//   * opening records the opener and moves focus into the dialog
//     (WCAG 2.4.3);
//   * closing returns focus to the opener;
//   * a document-level Tab handler wraps focus inside the visible
//     dialog (focus trap — WCAG 2.1.2 keyboard users can otherwise
//     tab into the inert page behind the backdrop).
const _FOCUSABLE_SEL =
  'a[href], button:not([disabled]), input:not([disabled]), '
  + 'select:not([disabled]), textarea:not([disabled]), '
  + '[tabindex]:not([tabindex="-1"])';

function showModal(id) {
  const bd = document.getElementById(id);
  if (!bd) return;
  if (bd.hidden) bd._returnFocus = document.activeElement;
  bd.hidden = false;
  const modal = bd.querySelector(".modal") || bd;
  // Prefer the first field/button AFTER the header's close button so
  // screen-reader users land on content, not the close control.
  const focusables = Array.from(modal.querySelectorAll(_FOCUSABLE_SEL))
    .filter((n) => n.offsetParent !== null);
  const target = focusables.find((n) => !n.classList.contains("modal-close"))
    || focusables[0] || modal;
  if (target && target.focus) target.focus();
}

function hideModal(id) {
  const bd = typeof id === "string" ? document.getElementById(id) : id;
  if (!bd || bd.hidden) return;
  const hadFocus = bd.contains(document.activeElement);
  bd.hidden = true;
  const rf = bd._returnFocus;
  bd._returnFocus = null;
  // Only restore when focus was inside the dialog (or got dropped on
  // <body> by the hide) — never yank it from wherever the user went.
  const active = document.activeElement;
  if (rf && document.contains(rf) && (hadFocus || !active || active === document.body)) {
    rf.focus();
  }
}

function _visibleModalBackdrop() {
  for (const bd of document.querySelectorAll(".modal-backdrop")) {
    if (!bd.hidden) return bd;
  }
  return null;
}

// Focus trap: wrap Tab / Shift+Tab inside the open custom modal. The
// native settings <dialog> traps on its own; card overlays (single
// focusable scrim) are handled by their own key handlers.
document.addEventListener("keydown", (e) => {
  if (e.key !== "Tab") return;
  const bd = _visibleModalBackdrop();
  if (!bd) return;
  const modal = bd.querySelector(".modal") || bd;
  const focusables = Array.from(modal.querySelectorAll(_FOCUSABLE_SEL))
    .filter((n) => n.offsetParent !== null);
  if (!focusables.length) return;
  const first = focusables[0];
  const last = focusables[focusables.length - 1];
  const inside = modal.contains(document.activeElement);
  if (e.shiftKey) {
    if (!inside || document.activeElement === first) {
      e.preventDefault();
      last.focus();
    }
  } else if (!inside || document.activeElement === last) {
    e.preventDefault();
    first.focus();
  }
});

let _activeDeckId = null;
// AbortController for the currently in-flight audit stream. Reset on
// every loadAdvise() call so switching decks / re-running the audit
// cancels the previous Claude call instead of letting the stream
// keep running in the background (consuming SSE bandwidth and, more
// importantly, an Anthropic API charge for the user's BYO key).
let _auditAbortController = null;
// Bumped every time the dashboard is rebuilt (and when a deck switch blanks
// it). The background panel loaders capture it when they start and check
// it after each await: #dashboard is ONE element reused for every deck, so
// a loader started for deck A would otherwise append its panel under deck
// B, or twice after a soft refresh of the same deck.
let _dashboardRenderSeq = 0;

function _isStaleDashboardLoad(renderSeq, deckId) {
  return renderSeq !== _dashboardRenderSeq || _activeDeckId !== deckId;
}

// The audit panel (#sug-panel) is the one part of the dashboard that is
// expensive to rebuild: it can hold a paid Claude audit, a "Saved audit
// #N" confirmation, or a stream that is still running. #dashboard is
// wiped and rebuilt on every refresh (an Edit save, Save iteration,
// Attach Moxfield URL, the bracket Override, a second click on the
// active deck), so the panel is lifted out before the wipe and put back
// by renderDashboard. Only ever for the SAME deck: switching decks
// drops it.
let _stashedAuditPanel = null;   // { deckId, node } or null

function _stashAuditPanel() {
  const node = document.getElementById("sug-panel");
  if (!node || !node._auditDeckId || node._auditDeckId !== _activeDeckId) return;
  node.remove();
  _stashedAuditPanel = { deckId: node._auditDeckId, node };
}

function _takeStashedAuditPanel(deckId) {
  const kept = _stashedAuditPanel;
  _stashedAuditPanel = null;
  return (kept && kept.deckId === deckId) ? kept.node : null;
}

const AUDIT_STALE_MSG =
  "The deck file was saved after this audit ran. These suggestions "
  + "describe the earlier list. Run the audit again to refresh them.";

function _auditStaleNote() {
  return el("p", { class: "status-warn audit-stale-note", role: "status" },
    AUDIT_STALE_MSG);
}

// Mark the kept audit of `deckId` as describing an older deck list.
function _markAuditStale(deckId) {
  const node = document.getElementById("sug-panel")
    || (_stashedAuditPanel && _stashedAuditPanel.node);
  if (!node || node._auditDeckId !== deckId) return;
  node._auditStale = true;
  if (node.querySelector(".audit-stale-note")) return;
  const heading = node.querySelector("h3");
  const note = _auditStaleNote();
  if (heading && heading.nextSibling) node.insertBefore(note, heading.nextSibling);
  else node.appendChild(note);
}

async function selectDeck(deckId, li, opts) {
  // ``opts.soft`` (default false) skips the blanking step: keeps the
  // existing dashboard rendered while the new data is fetched, then
  // swaps it in. Used by Edit-deck saves so the UI doesn't flicker
  // through 5+ seconds of "Loading" while Scryfall resolves any
  // newly-added cards.
  const soft = opts && opts.soft;
  const sameDeck = _activeDeckId === deckId;
  // Cancel any in-flight audit stream for the PREVIOUS deck. A refresh
  // of the same deck (soft, or a second click on the active row) keeps
  // the stream: its panel is carried across the rebuild below.
  if (!sameDeck && _auditAbortController) {
    try { _auditAbortController.abort(); } catch (_e) { /* ignore */ }
    _auditAbortController = null;
  }
  // A hard reload of the same deck blanks the dashboard below, so lift
  // the panel out first. A soft refresh leaves it on screen until
  // renderDashboard swaps the rest around it.
  if (!sameDeck) _stashedAuditPanel = null;
  else if (!soft) _stashAuditPanel();
  _activeDeckId = deckId;
  highlight(li, deckId);
  // Selecting a deck on mobile closes the slide-in drawer so the freshly
  // loaded dashboard is visible. Inert on desktop (no drawer-open class).
  closeDrawer();
  const dash = $("dashboard");
  if (!soft) {
    _dashboardRenderSeq++;  // the old dashboard is gone; drop its loaders
    dash.innerHTML = '<p class="empty-state">Loading...</p>';
  } else {
    // Add a translucent loading badge in-corner so the user knows
    // a refresh is in flight without losing their place.
    let badge = document.getElementById("_soft-refresh-badge");
    if (!badge) {
      badge = el(
        "div",
        {
          id: "_soft-refresh-badge",
          style: "position: fixed; top: 12px; right: 16px; "
               + "background: var(--panel); color: var(--muted); "
               + "border: 1px solid var(--border); border-radius: 6px; "
               + "padding: 4px 10px; font-size: 12px; z-index: 200;",
        },
        "Refreshing...",
      );
      document.body.appendChild(badge);
    }
  }
  try {
    // Progressive load: `/api/dashboard/core` skips the two slow
    // attachments (printing savings and the lift-picks corpus scan)
    // that used to keep a freshly imported premade deck on a bare
    // "Loading" for up to ~90s. Those tiles render as skeletons and are
    // filled by loadDashboardSections() below.
    // An Override picked earlier for this deck still applies: the
    // dashboard is asked for at that bracket, not at the filename tag.
    const picked = _bracketOverrideOf(deckId);
    const [data, iters] = await Promise.all([
      fetchJSON(
        `/api/dashboard/core?deck=${encodeURIComponent(deckId)}`
        + _bracketOverrideQuery(deckId),
      ),
      fetchJSON(`/api/iterations?deck=${encodeURIComponent(deckId)}`),
    ]);
    // Stale-response guard: if the user clicked another deck while
    // these fetches were in flight, drop this (slower) result instead
    // of overwriting the newer deck's dashboard.
    if (_activeDeckId !== deckId) return;
    const keptAudit = renderDashboard(data, iters.iterations || []);
    // Fill the deferred tiles. Not awaited: the dashboard is already
    // on screen and each section resolves into its own skeleton.
    loadDashboardSections(deckId, data.deferred_sections, picked);
    // ONE automatic audit at most, and never over an audit the panel
    // already holds for this deck:
    //   * auto-audit-on-load (a preference) fires on a real deck load,
    //     not on a soft refresh - a refresh after "Save audit to log"
    //     used to delete the result it had just saved and replace it
    //     with a heuristic run;
    //   * "Load and audit" on a fresh build asks for it explicitly.
    // Forced to "heuristic": it runs without a click, so it must never
    // spend Anthropic tokens. Not awaited, and no scroll (the user did
    // not ask to be taken to the audit panel).
    const wantAudit = !!(opts && opts.improveAfterLoad)
      || (!soft && getAutoAuditPref());
    if (wantAudit && !keptAudit && _activeDeckId === deckId) {
      loadAdvise("heuristic");
    }
  } catch (e) {
    // Same stale guard on the error path: a late failure for a deck
    // the user already left must not blank the deck they're viewing.
    if (_activeDeckId !== deckId) return;
    _stashedAuditPanel = null;
    setMessage(dash, "empty-state", `Error loading: ${e.message}`);
  } finally {
    const badge = document.getElementById("_soft-refresh-badge");
    if (badge) badge.remove();
  }
}

let _proposeMode = "ab";   // "ab" (Run A/B sim) or "save" (Edit deck)
// A/B sim runs, one record per deck:
//   { deckId, jobId, submittedText, meta: {games, mode, bracket,
//     totalGames, startedAt}, live, progress, report, error,
//     lostContact, restored, savedIterationId }
// The record - not the modal DOM - owns the run. A pod sim takes many
// minutes and the user is told they may close the dialog, so the result
// must survive closing/reopening it, switching decks and coming back,
// and a page reload (job ids are mirrored into sessionStorage; the
// server keeps finished reports on disk). Polling runs for every live
// record regardless of which deck is selected; rendering happens only
// when that deck's A/B dialog is the one on screen.
const _simRuns = new Map();
const _SIM_JOBS_KEY = "cb.sim.jobs";
const _SIM_POLL_FIRST_MS = 2000;
const _SIM_POLL_STEP_MS = 500;
const _SIM_POLL_MAX_MS = 5000;
// Consecutive failed polls (network error or 5xx) before the run is
// reported as out of contact. One dropped request used to end polling
// for good.
const _SIM_POLL_MAX_FAILURES = 5;
// True while a save (PUT) or a sim start (POST) is in flight.
let _proposeBusy = false;

function _persistSimRuns() {
  try {
    const out = {};
    for (const [deckId, rec] of _simRuns) {
      if (!rec.jobId || (rec.error && !rec.lostContact)) continue;
      out[deckId] = {
        jobId: rec.jobId,
        submittedText: rec.submittedText,
        meta: rec.meta,
        savedIterationId: rec.savedIterationId || null,
      };
    }
    sessionStorage.setItem(_SIM_JOBS_KEY, JSON.stringify(out));
  } catch (_e) { /* storage unavailable: the run still lives in memory */ }
}

function _restoreSimRuns() {
  let stored;
  try { stored = JSON.parse(sessionStorage.getItem(_SIM_JOBS_KEY) || "{}"); }
  catch (_e) { return; }
  if (!stored || typeof stored !== "object") return;
  for (const [deckId, v] of Object.entries(stored)) {
    if (!v || typeof v.jobId !== "string"
        || typeof v.submittedText !== "string") continue;
    const rec = {
      deckId,
      jobId: v.jobId,
      submittedText: v.submittedText,
      meta: (v.meta && typeof v.meta === "object") ? v.meta : {},
      live: true,
      progress: null,
      report: null,
      error: null,
      lostContact: false,
      restored: true,
      savedIterationId: v.savedIterationId || null,
    };
    _simRuns.set(deckId, rec);
    _pollSimJob(rec, 0);
  }
}

function _simRunningText(rec) {
  const m = rec.meta || {};
  const kind = m.mode === "1v1" ? "1v1" : "pod";
  const head = `Running ${m.totalGames != null ? m.totalGames : "the"} `
    + `${kind} games on B${m.bracket != null ? m.bracket : "?"} via Forge`;
  const prog = rec.progress;
  if (prog && prog.pods_total) {
    return `${head} - pod ${prog.pods_done}/${prog.pods_total}...`;
  }
  return `${head} - ${m.etaStr || "working"}...`;
}

// Poll one run until it is done, failed or out of contact. Independent
// of the selected deck and of the dialog being open.
function _pollSimJob(rec, firstDelayMs) {
  let delay = _SIM_POLL_FIRST_MS;
  let failures = 0;
  const finish = () => {
    rec.live = false;
    _persistSimRuns();
    const visible = _renderSimRun(rec.deckId);
    if (!visible) {
      flashStatus(rec.error
        ? `A/B sim for ${rec.deckId} failed. Open Propose changes to see why.`
        : `A/B sim for ${rec.deckId} finished. Open Propose changes to see it.`);
    }
  };
  const tick = async () => {
    if (_simRuns.get(rec.deckId) !== rec) return;   // superseded or dropped
    let job = null;
    let status = 0;
    let netError = "";
    try {
      const resp = await fetch(`/api/sim_job/${encodeURIComponent(rec.jobId)}`);
      status = resp.status;
      job = await resp.json();
    } catch (err) {
      job = null;
      netError = (err && err.message) || "network error";
    }
    if (_simRuns.get(rec.deckId) !== rec) return;
    if (job && status >= 200 && status < 300) {
      failures = 0;
      if (job.status === "done") {
        rec.report = job.report;
        finish();
        return;
      }
      if (job.status === "failed") {
        rec.error = job.error || "sim failed";
        finish();
        return;
      }
      rec.progress = job.progress || rec.progress;
      _renderSimRun(rec.deckId);
    } else if (job && status >= 400 && status < 500) {
      if (rec.restored && status === 404) {
        // A job id remembered from before a reload that the server no
        // longer knows: nothing to show, forget it quietly.
        _simRuns.delete(rec.deckId);
        _persistSimRuns();
        _renderSimRun(rec.deckId);
        return;
      }
      rec.error = job.error || `HTTP ${status}`;
      finish();
      return;
    } else {
      failures += 1;
      if (failures >= _SIM_POLL_MAX_FAILURES) {
        rec.lostContact = true;
        rec.error = "lost contact with the server while waiting for job "
          + `${rec.jobId} (${netError || "HTTP " + status}). The run may `
          + "still be going: close and reopen this dialog to check again.";
        finish();
        return;
      }
    }
    delay = Math.min(delay + _SIM_POLL_STEP_MS, _SIM_POLL_MAX_MS);
    setTimeout(tick, delay);
  };
  setTimeout(tick, firstDelayMs == null ? delay : firstDelayMs);
}

// Shared Run/Save button state. The button is ONE element for every
// deck and both modes, so it is recomputed from the records rather than
// toggled by whichever handler ran last.
function _syncProposeRunButton() {
  const btn = $("propose-run");
  const saveDeckBtn = $("propose-save-deck");
  const rec = _simRuns.get(_activeDeckId);
  const live = !!(rec && rec.live);
  if (btn) {
    btn.disabled = _proposeBusy || (_proposeMode === "ab" && live);
  }
  if (saveDeckBtn) saveDeckBtn.disabled = _proposeBusy;
}

// Paint the run of `deckId` into the A/B dialog, if that dialog is the
// one showing this deck. Returns true when the user can see it.
function _renderSimRun(deckId, opts) {
  if (_activeDeckId !== deckId || _proposeMode !== "ab") return false;
  const modal = $("propose-modal");
  const result = $("propose-result");
  const statusNode = $("propose-status");
  if (!modal || !result || !statusNode) return false;
  _syncProposeRunButton();
  const rec = _simRuns.get(deckId);
  const visible = !modal.hidden;
  if (!rec) return visible;
  const fromCache = !!(opts && opts.fromCache);
  // Reopening must not bury a warning the open itself just raised (the
  // unverified [B] tag) under routine run chatter.
  const keepWarn = fromCache && statusNode.className === "status-warn";
  if (rec.live) {
    if (!keepWarn) setProposeStatus(_simRunningText(rec));
    return visible;
  }
  if (rec.error) {
    setProposeStatus(`Error: sim failed - ${rec.error}`, "warn");
    return visible;
  }
  if (!rec.report) return visible;
  if (!keepWarn) {
    setProposeStatus(`Done. ${rec.report.total_games} games played.`);
  }
  result.innerHTML = "";
  if (fromCache) {
    result.appendChild(el(
      "p",
      { class: "muted", style: "font-size: 12px;", "data-sim-note": "cached-run" },
      "Result of the last A/B run for this deck. It used the list that "
      + "was in the box when the run started, which is the list shown "
      + "above unless you have edited it since.",
    ));
  }
  renderProposeResult(result, rec.report, rec);
  return visible;
}

// Per-game wall-time (seconds) by bracket — conservative (slow side of the
// observed distribution) so ETAs don't breed "is it stuck?" questions. Pod =
// 4-player commander; duel = 1v1 (~3-5x faster). With parallel-pod dispatch,
// wall-time tracks the SLOWEST concurrent pod, not the sum.
const _POD_SEC_PER_GAME = { 1: 15, 2: 22, 3: 30, 4: 55, 5: 75 };
const _DUEL_SEC_PER_GAME = { 1: 4, 2: 6, 3: 8, 4: 14, 5: 22 };

// Bracket the dashboard tile shows for the active deck (stat_tiles.bracket
// of the last render), or null before a dashboard has loaded.
let _activeDeckTileBracket = null;
const _DEFAULT_BRACKET = 3;

// Brackets the user picked in the Bracket tile's Override dropdown, by
// deck id. Kept for the page session (not across reloads): an explicit
// Override wins over the filename's [Bn] tag for that deck's audits,
// sims and dashboard until the page is reloaded or another value is
// picked (owner decision 2027-01-01; a tagged deck used to run at its
// tag whatever the dropdown showed).
const _bracketOverrides = new Map();

function _bracketOverrideOf(deckId) {
  const v = Number(_bracketOverrides.get(deckId));
  return Number.isInteger(v) && v >= 1 && v <= 5 ? v : null;
}

// "&bracket=N" for a deck with an Override picked, else "".
function _bracketOverrideQuery(deckId) {
  const picked = _bracketOverrideOf(deckId);
  return picked != null ? `&bracket=${picked}` : "";
}

// The bracket an audit or sim of the active deck runs at: an explicit
// Override when one was picked, else the filename's [Bn] tag when it
// has one, else what the Bracket tile shows, else 3.
// An untagged deck used to run at B3 whatever its tile said.
function _bracketOfActiveDeck() {
  const picked = _bracketOverrideOf(_activeDeckId);
  if (picked != null) return picked;
  const m = (_activeDeckId || "").match(/\[B(\d)\]/);
  if (m) return parseInt(m[1], 10);
  const tile = Number(_activeDeckTileBracket);
  if (Number.isInteger(tile) && tile >= 1 && tile <= 5) return tile;
  return _DEFAULT_BRACKET;
}

// Estimated A/B-sim wall-clock. Returns { sec, str } where str is "~N min"
// (>=90s) or "~Ns". Shared by the live Games hint and the run-status line so
// the two never diverge.
function simEta(games, mode, bracket) {
  const table = (mode === "pod") ? _POD_SEC_PER_GAME : _DUEL_SEC_PER_GAME;
  const perGame = table[bracket] ?? table[3];
  const sec = games * perGame;
  const str = sec >= 90 ? `~${Math.round(sec / 60)} min` : `~${sec}s`;
  return { sec, str };
}

// R3 C-11 (2026-09-03): the Games radios are PER-POD counts and the sim
// runs one pod per filler pair in parallel, so "40" is 40 x pods games.
// The static HTML cannot know this host's pod count; fetch it once and
// rewrite each option's label + tooltip with the real total, the
// expected head-to-head decisive count (total x expected fraction — the
// same constants the CLI's --sim-games floor arithmetic uses) and the
// binomial noise 0.5/sqrt(decisive). The option that first clears the
// decisive floor is marked as the floor; 40/pod stays "recommended".
// R4 A-05/A-06 (2026-09-16): `mode` is "pod" or "1v1". A 1v1 run is one
// head-to-head series (compare_versions builds a single [old, new] pair
// and ignores filler_pairs), so pods = 1 there; the label used to promise
// "40/pod x 4 = 160 games" for a 40-game 1v1 run. The badge rule is
// `decisive > floor`, not `>=`: at decisive == floor the EXPECTATION sits
// exactly on the floor and roughly half of runs land short, so the
// wording says "expected to reach", never "cleared".
function describeGamesOption(gamesPerPod, settings, mode) {
  const onevone = mode === "1v1";
  const pods = onevone ? 1 : settings.filler_pairs;
  const total = gamesPerPod * pods;
  // No fillers in 1v1: every non-drawn game is a head-to-head decisive.
  const fraction = onevone ? 1 : settings.expected_decisive_fraction;
  const decisive = Math.round(total * fraction);
  const noise = decisive > 0 ? (0.5 / Math.sqrt(decisive)) : 1;
  const floor = settings.min_decisive_games;
  const clears = decisive > floor;
  const runShape = onevone
    ? `${gamesPerPod} head-to-head games (1v1: one pair, no pods) = ${total} games.`
    : `${gamesPerPod} games per pod x ${pods} parallel pods = ${total} pod games.`;
  let floorNote;
  if (clears) {
    floorNote = "expected to reach it (an expectation, not a guarantee - a run can land short and read inconclusive).";
  } else if (decisive === floor) {
    floorNote = "the expectation lands exactly on it, so about half of such runs fall short and read inconclusive.";
  } else {
    floorNote = "NOT expected to reach it - inconclusive is the likely verdict.";
  }
  return {
    total, decisive, noise, clears, pods,
    title: `${runShape} ~${decisive} head-to-head decisive games expected`
      + (onevone ? "" : " (fillers take ~half the wins)")
      + `; +/-${noise.toFixed(2)} head-to-head noise. `
      + `Verdict floor is ${floor} decisive: ${floorNote}`
      + (mode === "1v1"
        ? ` Wall time ~ ${total} games.`
        : ` Wall time ~ one pod (${gamesPerPod} games); JVM/CPU cost is all ${total}.`),
  };
}

// The last /api/sim_settings answer, kept so the labels can be recomputed
// when the mode radio changes and so the run-status line can print the
// run's TOTAL (R4 A-06) rather than the per-pod count.
let _simSettings = null;

function currentSimMode() {
  const modeEl = document.querySelector('input[name="mode"]:checked');
  return modeEl ? modeEl.value : "pod";
}

function applySimSettings(settings) {
  if (!settings || !settings.filler_pairs) return;
  _simSettings = settings;
  const mode = currentSimMode();
  let floorMarked = false;
  document.querySelectorAll('input[name="games"]').forEach((input) => {
    const label = input.closest("label");
    const span = label ? label.querySelector(".games-label") : null;
    if (!label || !span) return;
    const g = parseInt(input.value, 10);
    const d = describeGamesOption(g, settings, mode);
    let tag = "";
    if (d.clears && !floorMarked) { tag = " - verdict floor"; floorMarked = true; }
    if (g === 40) tag += " - recommended";
    const shape = mode === "1v1"
      ? `${g} games (1v1)`
      : `${g}/pod x ${d.pods} = ${d.total} games`;
    span.textContent = `${shape}`
      + ` (~${d.decisive} decisive, +/-${d.noise.toFixed(2)})${tag}`;
    label.title = d.title;
  });
}

// Total games the run will play, for the status line (R4 A-06): games x
// pods in pod mode, games in 1v1. Falls back to the per-pod count when
// /api/sim_settings has not answered.
function simTotalGames(games, mode) {
  if (mode === "pod" && _simSettings) {
    return describeGamesOption(games, _simSettings, mode).total;
  }
  return games;
}

function loadSimSettings() {
  fetch("/api/sim_settings")
    .then((r) => r.json())
    .then(applySimSettings)
    .catch(() => { /* placeholders already say totals are unknown */ });
}

// Update the live time hint next to the Games radios. Reads the currently
// checked games + mode and the active deck's bracket. No-op in save mode
// (the hint span is hidden with the rest of the sim controls).
function updateGamesEta() {
  const span = $("games-eta");
  if (!span) return;
  const gEl = document.querySelector('input[name="games"]:checked');
  const mEl = document.querySelector('input[name="mode"]:checked');
  if (_proposeMode === "save" || !gEl) { span.textContent = ""; return; }
  const games = parseInt(gEl.value, 10);
  const mode = mEl ? mEl.value : "pod";
  const bracket = _bracketOfActiveDeck();
  span.textContent = `${simEta(games, mode, bracket).str} on B${bracket}`;
}

// The deck editor's save-status line carries two very different kinds of
// message through one element: routine chatter ("Saving…", "Saved.",
// "Running 10 pod games…") and things the user is being asked to act on.
// Until 2026-08-20 both rendered in `.muted`, so the bracket-tag warning
// was the same grey as the "Saved." it replaced — a Playwright smoke
// could only tell them apart by reading the sentence, which is a fair
// proxy for how well a user distinguishes them at a glance. `kind`
// selects the severity class; every writer goes through here so a warn
// class can never be left behind on the next routine message.
function setProposeStatus(text, kind) {
  const node = $("propose-status");
  if (!node) return;
  node.className = kind === "warn" ? "status-warn" : "muted";
  node.textContent = text;
}

// One copy of the bracket-tag warning: it is shown both when a save
// raises the flag AND when the editor is reopened on a deck whose
// marker is still set, and those two must not drift apart.
const BRACKET_UNVERIFIED_MSG =
  "Saved - but the mainboard changed and this deck's [B] filename tag "
  + "was NOT re-verified. Re-estimate the bracket before using it as a "
  + "bracket-tagged reference deck.";
const BRACKET_UNVERIFIED_PENDING_MSG =
  "This deck's [B] filename tag was NOT re-verified after an earlier "
  + "mainboard change. Re-estimate the bracket before using it as a "
  + "bracket-tagged reference deck.";

const FORGE_NAMES_CHANGED_MSG =
  "Saved - but some card names were rewritten to the form Forge accepts: ";
const FORGE_NAMES_UNRESOLVED_MSG =
  "Saved - but Forge may drop these two-part card names (no card data "
  + "to pick the face by): ";
const PROPOSE_LOADING_TEXT = "Loading...";
const DISCARD_EDITS_MSG =
  "You have unsaved changes in this dialog. Close it and discard them?";

// Texts the deck editor may hold without counting as unsaved edits:
// what was loaded from disk, what the last save wrote, the list a sim
// run is using, the audit's proposed list. Anything else is typing the
// user would lose on close.
let _proposeCleanTexts = [];
// Bumped by every open; a slow GET for a deck the user already left
// must not fill the editor of the deck they opened next.
let _proposeOpenSeq = 0;
// `version` of the deck file the editor last read or wrote (GET and PUT
// /api/deck_text return it). Sent back as `base_version` so the server
// can refuse a save over a file that changed on disk meanwhile (409).
// null when the server did not send one.
let _proposeDiskVersion = null;
const DECK_CHANGED_ON_DISK_MSG =
  "Not saved: the deck file changed on disk after this dialog read it "
  + "(another tab, a CLI run or an import). Your text is still in the "
  + "box. ";

// A <textarea> hands back LF line endings whatever it was given, and
// deck files on Windows are CRLF: compare texts with endings folded, or
// an untouched deck always looks edited.
function _foldLineEndings(text) {
  return String(text == null ? "" : text).replace(/\r\n?/g, "\n");
}

function _proposeIsDirty() {
  const modal = $("propose-modal");
  const ta = $("propose-text");
  if (!modal || modal.hidden || !ta) return false;
  const current = _foldLineEndings(ta.value);
  return !_proposeCleanTexts.some((t) => _foldLineEndings(t) === current);
}

// Resolves true when the dialog finished opening for the deck that was
// active when it was asked to (false when the deck changed meanwhile).
async function openProposeModal(opts) {
  if (!_activeDeckId) return false;
  const deckId = _activeDeckId;
  const seq = ++_proposeOpenSeq;
  _proposeMode = (opts && opts.saveOnly) ? "save" : "ab";
  const modal = $("propose-modal");
  const ta = $("propose-text");
  const result = $("propose-result");
  const runBtn = $("propose-run");
  const saveDeckBtn = $("propose-save-deck");
  const intro = $("propose-intro");
  const simControls = modal.querySelectorAll(".propose-controls .games-radio");
  // Toggle UI between A/B sim and save-only modes.
  if (_proposeMode === "save") {
    runBtn.textContent = "Save changes";
    simControls.forEach((n) => { n.style.display = "none"; });
    if (saveDeckBtn) saveDeckBtn.hidden = true;
    modal.querySelector(".modal h2").textContent = "Edit deck";
    if (intro) {
      intro.textContent =
        "Edit the deck below. Save changes writes the list to the deck file.";
    }
  } else {
    runBtn.textContent = "Run A/B sim";
    simControls.forEach((n) => { n.style.display = ""; });
    if (saveDeckBtn) saveDeckBtn.hidden = false;
    modal.querySelector(".modal h2").textContent = "Propose changes";
    if (intro) {
      intro.textContent =
        "Edit the deck below, pick a game count, then run an A/B Forge "
        + "sim: old vs. new play head-to-head. The sim does not change "
        + "the deck file, and neither does saving its verdict. To keep "
        + "the list, use Save list to deck.";
    }
  }
  let rec = _simRuns.get(deckId) || null;
  if (_proposeMode === "ab" && rec && rec.lostContact) {
    // The earlier wait gave up after repeated failed polls; the job may
    // well have finished since. Ask again instead of showing a stale error.
    rec.lostContact = false;
    rec.error = null;
    rec.live = true;
    _pollSimJob(rec, 0);
  }
  setProposeStatus("");
  result.innerHTML = "";
  updateGamesEta();  // show the time hint for the current selection on open
  ta.value = PROPOSE_LOADING_TEXT;
  _proposeCleanTexts = [PROPOSE_LOADING_TEXT];
  _syncProposeRunButton();
  showModal("propose-modal");
  let body = null;
  let loadError = null;
  try {
    body = await fetchJSON(`/api/deck_text?deck=${encodeURIComponent(deckId)}`);
  } catch (err) {
    loadError = err;
  }
  if (seq !== _proposeOpenSeq || _activeDeckId !== deckId) return false;
  const diskText = body ? (body.text || "") : "";
  _proposeDiskVersion = (body && body.version != null) ? body.version : null;
  _proposeCleanTexts = [diskText];
  rec = _simRuns.get(deckId) || null;
  if (_proposeMode === "ab" && rec) {
    // Show the list the run is using / used, not the on-disk deck: a
    // reopened dialog used to show the old deck beside a result (or a
    // running sim) for a different list.
    ta.value = rec.submittedText;
    _proposeCleanTexts.push(rec.submittedText);
  } else {
    ta.value = diskText;
  }
  ta.focus();
  if (loadError) {
    setProposeStatus(`Could not load deck: ${loadError.message}`);
  } else if (body.bracket_tag_unverified) {
    // The GET reports the persisted marker too, so an unverified tag is
    // still visible after the user closes and reopens the editor.
    setProposeStatus(BRACKET_UNVERIFIED_PENDING_MSG, "warn");
  }
  if (_proposeMode === "ab") _renderSimRun(deckId, { fromCache: true });
  return true;
}

// Close a custom modal on the user's request (Escape, backdrop, the X).
// Asks first when the close would throw away something they typed.
// Code paths that close after a successful action call hideModal directly.
function requestCloseModal(id) {
  const bd = typeof id === "string" ? document.getElementById(id) : id;
  if (!bd || bd.hidden) return;
  let dirty = false;
  if (bd.id === "propose-modal") {
    dirty = _proposeIsDirty();
  } else if (bd.id === "new-deck-modal") {
    dirty = ["new-paste-text", "new-bulk-urls"].some((fieldId) => {
      const field = $(fieldId);
      return !!(field && field.value.trim());
    });
  }
  if (dirty && !window.confirm(DISCARD_EDITS_MSG)) return;
  hideModal(bd);
}

function closeProposeModal() {
  requestCloseModal("propose-modal");
}

// PUT `text` as the deck file of `deckId` and report what the server did
// with it. Shared by "Save changes" (Edit deck) and "Save list to deck"
// (the A/B dialog). Returns true when the file was written.
async function saveDeckTextFromEditor(deckId, text, opts) {
  const ta = $("propose-text");
  const closeOnClean = !!(opts && opts.closeOnClean);
  const previousDisk = _proposeCleanTexts[0];
  _proposeBusy = true;
  _syncProposeRunButton();
  setProposeStatus("Saving...");
  try {
    const resp = await fetch(
      `/api/deck_text?deck=${encodeURIComponent(deckId)}`,
      {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(
          _proposeDiskVersion != null
            ? { text, base_version: _proposeDiskVersion }
            : { text },
        ),
      },
    );
    const body = await resp.json();
    // The user moved to another deck while the PUT was in flight: the
    // file is written, but this dialog now belongs to the other deck.
    const stillHere = _activeDeckId === deckId;
    if (resp.status === 409 && stillHere) {
      _showDeckChangedOnDisk(deckId, text, body, opts);
      return false;
    }
    if (!resp.ok) {
      // Covers the 400s (no [Main], a card line with a quantity over
      // 100) and the 404 for a deck deleted meanwhile: the server's
      // sentence is the message.
      if (stillHere) {
        setProposeStatus(
          `Error: ${body.error || resp.status}`
          + (body.detail ? ` - ${body.detail}` : "")
          + (resp.status === 404
            ? " The deck file is gone; your text is still in the box."
            : ""),
          "warn",
        );
      }
      return false;
    }
    if (!stillHere) return true;
    if (body.version != null) _proposeDiskVersion = body.version;
    // What was just written is no longer an unsaved edit.
    _proposeCleanTexts.push(text);
    // Things the user is being asked to act on keep the dialog OPEN
    // with warn styling; a toast on a dialog that just closed is not a
    // warning anybody reads.
    //   * bracket_tag_unverified: the [B<n>] filename tag has no
    //     measurement behind it (persisted in the deck's [metadata]).
    //   * forge_names: the server rewrote "Front // Back" lines to the
    //     name Forge accepts, or could not decide for some of them (in
    //     which case Forge may drop the card).
    const names = body.forge_names || {};
    const changed = Array.isArray(names.changed) ? names.changed : [];
    const unresolved = Array.isArray(names.unresolved) ? names.unresolved : [];
    const warnings = [];
    if (body.bracket_tag_unverified) warnings.push(BRACKET_UNVERIFIED_MSG);
    if (changed.length) {
      warnings.push(FORGE_NAMES_CHANGED_MSG
        + changed.map((c) => `${c.old} -> ${c.new}`).join("; ") + ".");
    }
    if (unresolved.length) {
      warnings.push(FORGE_NAMES_UNRESOLVED_MSG + unresolved.join("; ") + ".");
    }
    if (warnings.length) {
      setProposeStatus(warnings.join(" "), "warn");
    } else if (closeOnClean) {
      setProposeStatus("Saved.");
      hideModal("propose-modal");
    } else {
      setProposeStatus("Saved to the deck file.");
    }
    if (changed.length && ta && ta.value === text) {
      // Show what is on disk now, so the box matches the file.
      try {
        const fresh = await fetchJSON(
          `/api/deck_text?deck=${encodeURIComponent(deckId)}`,
        );
        if (_activeDeckId === deckId && ta.value === text) {
          ta.value = fresh.text || "";
          _proposeCleanTexts.push(ta.value);
          if (fresh.version != null) _proposeDiskVersion = fresh.version;
        }
      } catch (_e) { /* the warning above already names the changes */ }
    }
    // An audit kept on screen now describes the previous list.
    if (_foldLineEndings(text) !== _foldLineEndings(previousDisk)) {
      _markAuditStale(deckId);
    }
    // Soft-refresh: keep the prior dashboard visible while the new
    // data fetches in background.
    selectDeck(deckId, null, { soft: true });
    return true;
  } catch (err) {
    if (_activeDeckId === deckId) setProposeStatus(`Save failed: ${err.message}`);
    return false;
  } finally {
    _proposeBusy = false;
    _syncProposeRunButton();
  }
}

// The save was refused with 409: the file is not the one this dialog
// read. Nothing is thrown away: the text stays in the box and the user
// picks between looking at the file as it is now and saving over it.
function _showDeckChangedOnDisk(deckId, text, body, opts) {
  const node = $("propose-status");
  setProposeStatus(
    DECK_CHANGED_ON_DISK_MSG + (body && body.error ? `(${body.error}) ` : ""),
    "warn",
  );
  const reloadBtn = el("button", { class: "btn-sm", type: "button" },
    "Reload from disk");
  reloadBtn.title = "Replace the text in the box with the deck file as it "
    + "is now. Asks first, because it discards your text.";
  reloadBtn.addEventListener("click", async () => {
    if (_activeDeckId !== deckId) return;
    if (!window.confirm(
      "Replace the text in the box with the deck file as it is now? "
      + "Your unsaved text is discarded.",
    )) return;
    try {
      const fresh = await fetchJSON(
        `/api/deck_text?deck=${encodeURIComponent(deckId)}`,
      );
      if (_activeDeckId !== deckId) return;
      $("propose-text").value = fresh.text || "";
      _proposeCleanTexts = [fresh.text || ""];
      _proposeDiskVersion = fresh.version != null ? fresh.version : null;
      setProposeStatus("Reloaded the deck file from disk.");
    } catch (err) {
      setProposeStatus(`Could not reload the deck: ${err.message}`, "warn");
    }
  });
  const overwriteBtn = el("button", { class: "btn-sm", type: "button" },
    "Save my text anyway");
  overwriteBtn.title = "Overwrite the deck file as it is now with the "
    + "text in the box.";
  overwriteBtn.addEventListener("click", () => {
    if (_activeDeckId !== deckId) return;
    // Save against the version the server just reported, so only a
    // further change in between is refused again.
    _proposeDiskVersion =
      (body && body.current_version != null) ? body.current_version : null;
    saveDeckTextFromEditor(deckId, $("propose-text").value, opts);
  });
  node.appendChild(reloadBtn);
  node.appendChild(document.createTextNode(" "));
  node.appendChild(overwriteBtn);
}

// "Save list to deck" in the A/B dialog: the one way to APPLY a proposed
// list. Saving a verdict only writes a knowledge-log row.
async function saveProposedListToDeck() {
  if (!_activeDeckId || _proposeMode !== "ab") return;
  const deckId = _activeDeckId;
  const text = $("propose-text").value;
  if (!window.confirm(
    `Overwrite the deck file of "${deckId}" with the list in the box? `
    + "The current file contents are replaced.",
  )) return;
  await saveDeckTextFromEditor(deckId, text, { closeOnClean: false });
}

async function runProposeSwap() {
  if (!_activeDeckId) return;
  const ta = $("propose-text");
  const result = $("propose-result");
  const deckId = _activeDeckId;

  if (_proposeMode === "save") {
    // Edit-only path: PUT the new text and reload the dashboard.
    await saveDeckTextFromEditor(deckId, ta.value, { closeOnClean: true });
    return;
  }

  const existing = _simRuns.get(deckId);
  if (existing && existing.live) return;   // one Forge run per deck at a time
  const games = parseInt(
    document.querySelector('input[name="games"]:checked').value, 10,
  );
  const mode = currentSimMode();
  // Resolved up here so the ETA copy can factor it in: B4/B5 games run
  // 2-3x longer than B3, so a flat estimate misled users about how long
  // to wait.
  const bracket = _bracketOfActiveDeck();
  const submittedText = ta.value;
  const meta = {
    games,
    mode,
    bracket,
    // Status line prints the run's TOTAL (R4 A-06), not the per-pod count.
    totalGames: simTotalGames(games, mode),
    etaStr: simEta(games, mode, bracket).str,
    startedAt: Date.now(),
  };
  result.innerHTML = "";
  _proposeBusy = true;
  _syncProposeRunButton();
  setProposeStatus(_simRunningText({ meta, progress: null }));
  try {
    // Async contract (2026-07-21): POST returns {job_id} immediately,
    // then GET /api/sim_job/<id> is polled (see _pollSimJob). Polling
    // keeps every request short; a sync POST could outlast a read
    // timeout and lose the response of a run that finished.
    const startResp = await fetch("/api/propose_swap_async", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        deck: deckId,
        new_text: submittedText,
        games,
        bracket,
        mode,
      }),
    });
    const startBody = await startResp.json();
    if (!startResp.ok) {
      // Validation/staging/availability errors come back synchronously
      // here, before any job is created.
      if (_activeDeckId === deckId) {
        setProposeStatus(`Error: ${startBody.error || startResp.status}${
          startBody.detail ? " - " + startBody.detail : ""
        }`);
      }
      return;
    }
    const rec = {
      deckId,
      jobId: startBody.job_id,
      submittedText,
      meta,
      live: true,
      progress: null,
      report: null,
      error: null,
      lostContact: false,
      restored: false,
      savedIterationId: null,
    };
    _simRuns.set(deckId, rec);
    _persistSimRuns();
    // The submitted list is what a reopened dialog shows, so it is not
    // an unsaved edit.
    if (_activeDeckId === deckId) _proposeCleanTexts.push(submittedText);
    _pollSimJob(rec);
  } catch (err) {
    if (_activeDeckId === deckId) setProposeStatus(`Network error: ${err.message}`);
  } finally {
    _proposeBusy = false;
    _syncProposeRunButton();
  }
}

// Pods that crashed or hit the dead-pod timeout. compare() leaves their
// games out of every count, so a result with any of these rests on
// fewer games than were asked for. Returns null for a clean run.
function renderPodFailureBanner(body) {
  const failed = Number(body.failed_pods) || 0;
  const timedOut = Number(body.timed_out_pods) || 0;
  if (failed <= 0 && timedOut <= 0) return null;
  const planned = body.pods_planned || body.pods_completed || failed;
  const banner = el("div", {
    class: "status-warn pod-failure-banner",
    role: "alert",
    "data-sim-note": "pod-failures",
  });
  const excluded = Number(body.excluded_games) || 0;
  banner.appendChild(el(
    "p", { style: "margin: 0 0 4px; font-weight: 600;" },
    `${countNoun(failed, "pod")} of ${planned} did not finish`
    + (timedOut > 0 ? ` (${timedOut} timed out)` : "")
    + (excluded > 0 ? `; ${countNoun(excluded, "game")} left out of the counts` : "")
    + ". This result rests on fewer games than requested.",
  ));
  const failures = Array.isArray(body.pod_failures) ? body.pod_failures : [];
  const fromSummaries = Array.isArray(body.pod_summaries)
    ? body.pod_summaries.filter((p) => p && p.pod_failed)
    : [];
  const lines = failures.length
    ? failures.map((f) => `Pod ${f.pod_index != null ? f.pod_index : "?"}: `
        + (f.reason || (f.timed_out ? "timed out" : "failed"))
        + (f.returncode != null ? ` (exit code ${f.returncode})` : ""))
    : fromSummaries.map((p) => `Pod ${p.pod_index}: `
        + (p.failure_reason || "failed"));
  if (lines.length) {
    const ul = el("ul", { style: "margin: 0; padding-left: 18px; font-size: 12px;" });
    for (const line of lines) ul.appendChild(el("li", {}, line));
    banner.appendChild(ul);
  }
  return banner;
}

// `rec` is the sim-run record the report belongs to (see _simRuns). It
// pins the Save block to the run's own deck and list, so a result
// re-rendered later can never be saved against another deck.
function renderProposeResult(container, body, rec) {
  const wrap = el("div");
  const totalGames = (body.old_games || 0) + (body.new_games || 0) + (body.draws || 0);
  const podBanner = renderPodFailureBanner(body);
  if (!body.total_games || totalGames === 0) {
    wrap.appendChild(el(
      "div", { class: "propose-winner tie" },
      "No games completed",
    ));
    if (podBanner) {
      // Every pod died: the reasons above are the story, not the deck's
      // card count.
      wrap.appendChild(podBanner);
    } else {
      // Forge ran but no games completed: usually the proposed deck
      // failed Forge's legality check. Don't pretend it was a tie.
      wrap.appendChild(el(
        "p", { class: "muted" },
        "Forge ran but reported zero games. Most common cause: the " +
        "proposed deck has the wrong card count (Commander needs " +
        "mainboard + commanders = 100 exactly: 99+1, or 98+2 with " +
        "partners). Check the textarea above and re-run.",
      ));
    }
    container.appendChild(wrap);
    return;
  }
  if (podBanner) wrap.appendChild(podBanner);
  const winnerCls = body.winner === "tie" ? "tie" : body.winner;
  wrap.appendChild(el(
    "div", { class: `propose-winner ${winnerCls}` },
    body.winner === "tie"
      ? "Tie game"
      : `Winner: ${body.winner === "new" ? "new version" : "old version"} (margin ${body.margin})`,
  ));
  const grid = el("div", { class: "propose-result" });
  grid.appendChild(rowEl("Old wins", `${body.old_wins} / ${body.old_games}`));
  grid.appendChild(rowEl("New wins", `${body.new_wins} / ${body.new_games}`));
  grid.appendChild(rowEl("Draws", String(body.draws)));
  // Games Forge's own clock stopped: a subset of the draws, never wins.
  if (body.clock_draws != null) {
    const rate = body.clock_draw_rate != null
      ? ` (${Math.round(body.clock_draw_rate * 100)}% of games)` : "";
    grid.appendChild(rowEl("Stopped by Forge's clock", `${body.clock_draws}${rate}`));
  }
  grid.appendChild(rowEl("Mode", body.mode));
  grid.appendChild(rowEl("Bracket", String(body.bracket)));
  grid.appendChild(rowEl("Cards added", String((body.diff?.added || []).length)));
  grid.appendChild(rowEl("Cards removed", String((body.diff?.removed || []).length)));
  grid.appendChild(rowEl("Games per pod", String(body.games_per_pod)));
  // Sprint 1B telemetry: show pod count and an early-stop note when
  // adaptive early-stop cut the run short. The verdict is robust
  // because the remaining pods couldn't have flipped it; we just
  // saved wall-time.
  if (body.pods_planned && body.pods_planned > 1) {
    // pods_completed counts crashed pods too; show the pods that
    // actually produced games.
    const failedPods = Number(body.failed_pods) || 0;
    const finished = Math.max(0, (body.pods_completed || 0) - failedPods);
    grid.appendChild(rowEl(
      "Pods",
      `${finished} / ${body.pods_planned}`
      + (failedPods > 0 ? ` (${failedPods} failed)` : "")
      + (body.stopped_early ? " (stopped early - verdict locked)" : ""),
    ));
  }
  wrap.appendChild(grid);

  // Weak-evidence caution: the deck or the swapped card is combo /
  // control flavoured, which Forge's AI plays badly. Advisory only.
  // When the server could not read card text for the lists it says so
  // (checked === false), as the CLI does: silence there must not read
  // as "no caution applies". data-sim-note marks the three notes for the
  // web smoke (tests/e2e/sim-notes.spec.js).
  const noteStyle = "margin-top: 4px; font-size: 12px;";
  const caution = body.evidence_caution;
  if (caution && caution.weak_evidence && caution.text) {
    wrap.appendChild(el(
      "p",
      { class: "muted", style: noteStyle, "data-sim-note": "evidence-caution" },
      caution.text,
    ));
  } else if (caution && caution.checked === false) {
    wrap.appendChild(el(
      "p",
      { class: "muted", style: noteStyle, "data-sim-note": "evidence-caution" },
      "(combo/control caution not checked: card text for this deck is "
      + "not in the local cache)",
    ));
  }

  // Was each added card actually played in the sims? (sim_card_use.)
  // Not tested: the result says nothing about that card. The cards that
  // WERE played are listed as well, so the note is not only bad news.
  // A report without the block (older report, or a run that kept no
  // game log) says "not tracked" rather than nothing.
  const use = body.added_card_use;
  if (use && use.tracked) {
    const cards = Array.isArray(use.cards) ? use.cards : [];
    if (use.not_tested && use.text) {
      wrap.appendChild(el(
        "p",
        { class: "muted", style: noteStyle, "data-sim-note": "added-card-use" },
        use.text,
      ));
    }
    // "Played" = cast, played as a land, or used without a cast. An
    // unplayed land is exempt and not listed either way.
    const played = cards.filter(
      (c) => c && c.text && (c.state === "cast" || c.state === "used_not_cast"),
    );
    if (played.length > 0) {
      wrap.appendChild(el(
        "p",
        { class: "muted", style: noteStyle, "data-sim-note": "added-card-played" },
        "Added cards in the sims: " + played.map((c) => c.text).join(" "),
      ));
    }
  } else {
    wrap.appendChild(el(
      "p",
      { class: "muted", style: noteStyle, "data-sim-note": "added-card-use" },
      "Added-card use: not tracked for this run.",
    ));
  }

  // Sprint 1C telemetry: list any pods whose intra-pod abort fired,
  // so the user understands why some pods reported < games_per_pod
  // games. This is informational — the verdict is unaffected.
  if (Array.isArray(body.pod_summaries)) {
    const aborted = body.pod_summaries.filter((p) => p.intra_pod_aborted);
    if (aborted.length > 0) {
      const note = el(
        "p",
        { class: "muted", style: "margin-top: 4px; font-size: 12px;" },
      );
      const pieces = aborted.map(
        (p) => `Pod ${p.pod_index} stopped at ${p.games_actually_played}/${body.games_per_pod}`,
      );
      note.textContent =
        "Intra-pod stop (verdict locked mid-pod): " + pieces.join("; ");
      wrap.appendChild(note);
    }
  }

  // Save-to-knowledge-log block. Persists the audit_manifest + sim_report
  // + a manual verdict so Phase 3 ML has training rows. The default
  // verdict is the SERVER's `suggested_verdict` (the same exact binomial
  // test the CLI writers use) and the user can override it.
  wrap.appendChild(renderSaveIterationBlock(body, rec));

  container.appendChild(wrap);
}

// What saving a verdict does and does not do. "Kept (apply changes)"
// used to promise a deck write that no code performed.
const SAVE_ITERATION_HELP =
  "Saving writes one row to the knowledge log. It does not change the "
  + "deck file, whichever verdict you pick. To apply the simulated list, "
  + "use Save list to deck next to the Run button.";

function renderSaveIterationBlock(body, rec) {
  // The deck and list this result belongs to. Read from the run record,
  // not from whatever deck is selected when Save is clicked.
  const deckId = (rec && rec.deckId) || _activeDeckId;
  const submittedText = rec ? rec.submittedText : null;
  const auditForDeck = () =>
    (_lastAuditManifest && _lastAuditManifest.deck_id === deckId)
      ? _lastAuditManifest : null;
  const block = el("div", { class: "save-iteration-block" });
  block.appendChild(el("h4", { style: "margin-top: 16px;" }, "Save to knowledge log"));
  block.appendChild(el(
    "p",
    { class: "muted", style: "font-size: 12px; margin: 0 0 6px;",
      "data-save-help": "log-only" },
    SAVE_ITERATION_HELP,
  ));
  if (!auditForDeck()) {
    block.appendChild(el(
      "p", { class: "muted" },
      "Run an audit first so the saved iteration includes the full add/cut manifest. "
      + "(You can still save without it; just the sim_report will be persisted.)",
    ));
  }
  // Verdict radios.
  const fs = el("fieldset", { class: "games-radio" });
  fs.appendChild(el("legend", {}, "Verdict:"));
  // The default comes from the SERVER's suggested_verdict, which runs the
  // same exact two-sided binomial test + 20-decisive floor every CLI
  // writer uses (see web/_helpers.suggested_verdict).
  //
  // WHY not compute it here (2026-08-20): this used to be
  // `_decisive < 20 ? "inconclusive" : body.winner === "new" ? "kept" : …`,
  // and `winner` is ComparisonReport's ANY-lead field — so a 21-20 over 41
  // decisive games (p ≈ 1.0) pre-checked "Kept (apply changes)". That is
  // the era-3 margin rule the 2026-08-14 significance fix retired, and the
  // save writes the checked radio verbatim into a row stamped with the
  // CURRENT era, so accepting the default quietly put pre-fix labels into
  // the post-fix training pool. The fallback below keeps the old shape for
  // a report body that predates the field (a re-attached job report
  // persisted by an older server), minus the any-lead kept/reverted: an
  // unscored split defaults to "pending", never to an adopted swap.
  const suggestion = body.suggested_verdict || null;
  const _decisive = (body.old_wins || 0) + (body.new_wins || 0);
  const defaultVerdict = suggestion
    ? suggestion.verdict
    : (_decisive < 20 ? "inconclusive" : "pending");
  for (const [val, label] of [
    ["kept", "Kept (log only - deck file not changed)"],
    ["reverted", "Reverted (log only)"],
    ["neutral", "Neutral (true tie)"],
    ["inconclusive", "Inconclusive (too few games)"],
    ["pending", "Pending (decide later)"],
  ]) {
    const lbl = el("label");
    const inp = el("input", { type: "radio", name: "save-verdict", value: val });
    if (val === defaultVerdict) inp.checked = true;
    lbl.appendChild(inp);
    lbl.appendChild(document.createTextNode(" " + label));
    fs.appendChild(lbl);
  }
  block.appendChild(fs);

  // Show WHY that radio is pre-checked. A pre-selected label with no
  // stated basis is how the old any-lead default went unnoticed; the
  // p-value and the decisive-game count make the suggestion arguable
  // (and overriding it a deliberate act) instead of invisible.
  if (suggestion) {
    const hint = el("p", {
      class: "muted",
      style: "margin: 4px 0 0; font-size: 12px;",
    });
    const pTxt = suggestion.p_value == null
      ? ""
      : ` (exact two-sided p=${Number(suggestion.p_value).toFixed(3)}, `
        + `alpha=${suggestion.alpha})`;
    hint.textContent =
      `Suggested: ${suggestion.verdict}${pTxt} - `
      + `${suggestion.basis || ""} You can override it.`;
    // A partial run (pods failed or timed out, games left out) suggests
    // "pending"; the server's reason leads ``basis`` above. Marked so
    // the reason can be found on the page.
    if (suggestion.partial_run) {
      hint.setAttribute("data-sim-note", "partial-verdict");
    }
    block.appendChild(hint);
  }

  // Notes textarea.
  const notesLabel = el(
    "label", { class: "muted", for: "save-iteration-notes" }, "Notes (optional)");
  const notes = el("textarea", {
    id: "save-iteration-notes",
    rows: "2",
    placeholder: "Why did you keep / revert? (free text)",
    style: "width: 100%; margin-top: 4px;",
  });
  block.appendChild(notesLabel);
  block.appendChild(notes);

  // Save button + status line.
  const saveBtn = el("button", { class: "advise-btn" }, "Save iteration");
  // role=status: the outcome of a save is announced, not only painted.
  const saveStatus = el("div", {
    class: "muted", style: "margin-top: 6px;",
    role: "status", "aria-live": "polite",
  });
  if (rec && rec.savedIterationId) {
    // Re-rendered from the cached run after it was already saved:
    // a second click would write a duplicate row.
    saveBtn.disabled = true;
    saveStatus.textContent = `Saved iteration #${rec.savedIterationId}.`;
  }
  saveBtn.addEventListener("click", async () => {
    const verdictEl = block.querySelector('input[name="save-verdict"]:checked');
    const verdict = verdictEl ? verdictEl.value : "pending";
    const notesText = (notes.value || "").trim();
    saveBtn.disabled = true;
    saveStatus.textContent = "Saving...";

    // Compose audit_manifest from the most-recent audit (if any) plus
    // the diff returned by propose_swap. The diff is always reliable;
    // the manifest's rationale lines fall back to "" when no audit ran.
    const audit = auditForDeck();
    const manifest = audit
      ? {
          added: audit.added,
          removed: audit.removed,
          diagnosis: audit.diagnosis,
          weakness_signals: audit.weakness_signals,
          diff_added: (body.diff && body.diff.added) || [],
          diff_removed: (body.diff && body.diff.removed) || [],
        }
      : {
          added: [],
          removed: [],
          diff_added: (body.diff && body.diff.added) || [],
          diff_removed: (body.diff && body.diff.removed) || [],
        };

    const auditPriced = !!(audit && audit.total_price_usd != null);
    const payload = {
      deck_id: deckId,
      deck_name: deckDisplayName(deckId),
      bracket: body.bracket || (audit && audit.bracket) || _DEFAULT_BRACKET,
      audit_version: (audit && audit.audit_version) || null,
      audit_manifest: manifest,
      sim_report: body,
      verdict,
      verdict_notes: notesText || null,
      // Prefer the audit response's post-swap price since it reflects
      // the proposed deck. Fall back to the dashboard snapshot when no
      // audit ran or it omitted pricing.
      total_price_usd: auditPriced
        ? audit.total_price_usd : _lastDashboardPriceUsd,
      price_partial: auditPriced
        ? !!audit.price_partial : _lastDashboardPricePartial,
    };
    // The list that was SIMULATED. Without it the server snapshots the
    // on-disk deck (the pre-change list), and "Compare two versions"
    // between two saved sims shows no card change.
    if (submittedText != null) payload.deck_snapshot = submittedText;
    // Link to the previous row so the iteration graph has an edge.
    const parentId = _latestIterationIdByDeck.get(deckId);
    if (parentId != null) payload.parent_id = parentId;
    try {
      const resp = await fetch("/api/save_iteration", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const out = await resp.json();
      if (!resp.ok) {
        saveStatus.textContent = `Error: ${out.error || resp.status}${
          out.detail ? " - " + out.detail : ""
        }`;
        saveBtn.disabled = false;
        return;
      }
      const total = (out.stats && out.stats.total) || "?";
      saveStatus.textContent =
        `Saved iteration #${out.id} (verdict: ${out.verdict}). `
        + `knowledge_log now has ${total} rows. The deck file was not changed.`;
      // Leave button disabled: the row is persisted; clicking again
      // would write a duplicate.
      if (rec) {
        rec.savedIterationId = out.id;
        _persistSimRuns();
      }
      _noteSavedIteration(deckId, out.id);
      // Refresh the dashboard so the new row appears in the history
      // panel. Only when that deck is still the one on screen; a hidden
      // sidebar row (filter) is fine, selectDeck finds or skips it.
      if (_activeDeckId === deckId) selectDeck(deckId, null, { soft: true });
    } catch (err) {
      saveStatus.textContent = `Network error: ${err.message}`;
      saveBtn.disabled = false;
    }
  });
  block.appendChild(saveBtn);
  block.appendChild(saveStatus);
  return block;
}

// "[USER] Foo [B3]" -> "Foo": the deck_name stored with a saved row.
function deckDisplayName(deckId) {
  return String(deckId || "")
    .replace(/^\[USER\]\s*/, "")
    .replace(/\s*\[B\d\]$/, "")
    .trim() || deckId;
}

// Newest knowledge-log row id per deck, from the last /api/iterations
// answer plus any save made since. Sent as parent_id so consecutive web
// saves form a chain instead of unconnected boxes in the graph.
const _latestIterationIdByDeck = new Map();

function _noteSavedIteration(deckId, id) {
  const n = Number(id);
  if (!Number.isFinite(n)) return;
  const prev = _latestIterationIdByDeck.get(deckId);
  if (prev == null || n > prev) _latestIterationIdByDeck.set(deckId, n);
}

function rowEl(label, value) {
  const r = el("div", { class: "row" });
  r.appendChild(el("span", { class: "muted" }, label));
  r.appendChild(el("span", {}, value));
  return r;
}

// Most recent audit's proposed full-deck text — kept so the
// "Use this list" button can hand it to the Edit modal without
// re-fetching.
let _lastAuditProposed = null;

// Most recent audit's structured manifest (added/removed/diagnosis/bracket).
// Captured here so the post-sim "Save iteration" button can persist the
// full audit→sim record to knowledge_log.sqlite without a second API call.
// Keyed by deck id so switching decks mid-flow doesn't cross-contaminate.
let _lastAuditManifest = null;

// Snapshot of the dashboard's est_price_usd at the time the user last
// loaded a deck. Travels into save_iteration as total_price_usd so the
// knowledge log accumulates a cost-over-time series we can chart later.
// Reset to null on deck switch so we never persist a stale price for
// a deck the user moved away from.
let _lastDashboardPriceUsd = null;
// Whether that snapshot was computed with some cards unpriced (the
// tile's price_partial). Travels with it so the log row stays labeled.
let _lastDashboardPricePartial = false;

// Audit-backend preference. Stored in localStorage (browser-local).
// FP-011 unification: the BYO Anthropic key is NO LONGER kept in
// localStorage — it lives server-side in config.json (set via the
// Settings panel), and the audit endpoint resolves it (header →
// config.json → env). Any legacy browser-stored key is cleared on
// load (see clearLegacyAnthropicKey).
// The localStorage key keeps its legacy name "cb.audit.llm" so users
// who already toggled Claude don't lose their preference, but the
// accepted values expanded from "heuristic"/"claude" to also include
// "bracket_peers" (top-N highest-liked Moxfield decks at the same
// commander + bracket — see improvement_advisor._bracket_peers_recommendations).
const _LLM_PREF_KEY = "cb.audit.llm";
const _ANTHROPIC_KEY = "cb.audit.anthropic_key";  // legacy; cleared on load
const _CLAUDE_MODEL_KEY = "cb.audit.claude_model";
const _BUDGET_KEY = "cb.audit.budget";
// Owned-only audit pref (ManaFoundry parity). The collection itself is
// server-side state (Settings panel → /api/collection); this toggle
// only decides whether unowned adds are DROPPED (checked) or kept with
// a "not owned" badge (unchecked, the flag-mode default). Inert when
// no collection is registered.
const _OWNED_ONLY_KEY = "cb.audit.owned_only";

function getBudgetPref() {
  try { return localStorage.getItem(_BUDGET_KEY) === "1"; }
  catch (_e) { return false; }
}
function setBudgetPref(v) {
  try { localStorage.setItem(_BUDGET_KEY, v ? "1" : "0"); }
  catch (_e) { /* ignore */ }
}

function getOwnedOnlyPref() {
  try { return localStorage.getItem(_OWNED_ONLY_KEY) === "1"; }
  catch (_e) { return false; }
}
function setOwnedOnlyPref(v) {
  try { localStorage.setItem(_OWNED_ONLY_KEY, v ? "1" : "0"); }
  catch (_e) { /* ignore */ }
}

// Adaptive change budget — audit mode preference. Mirrors the
// server-side whitelist in routes_audit._AUDIT_MODE_OPTIONS; "" means
// "no cap" (the default, byte-identical to pre-feature audits).
// "auto" asks the server to resolve the tier from the deck's health
// score (the suggestion rendered next to the health-grade tile).
const _AUDIT_MODE_KEY = "cb.audit.mode";
const _AUDIT_MODE_OPTIONS = [
  { value: "", label: "Default (no cap)" },
  { value: "auto", label: "Auto (use health suggestion)" },
  { value: "polish", label: "Polish (5+5)" },
  { value: "overhaul", label: "Overhaul (15+15)" },
  { value: "rebuild", label: "Rebuild (30+30)" },
  { value: "free", label: "Free (uncapped)" },
];

function getAuditModePref() {
  try {
    const v = localStorage.getItem(_AUDIT_MODE_KEY) || "";
    return _AUDIT_MODE_OPTIONS.some((o) => o.value === v) ? v : "";
  } catch (_e) { return ""; }
}
function setAuditModePref(v) {
  try { localStorage.setItem(_AUDIT_MODE_KEY, v); } catch (_e) { /* ignore */ }
}

const _AUDIT_SOURCE_OPTIONS = [
  {
    value: "heuristic",
    label: "EDHREC heuristic (default, free, all brackets averaged)",
  },
  {
    value: "bracket_peers",
    label: "Bracket-peers (top-5 same-bracket Moxfield decks, archetype-aware)",
  },
  {
    value: "claude",
    label: "Claude analyst (LLM, costs Anthropic tokens)",
  },
];

function _auditSourceLabel(value) {
  const opt = _AUDIT_SOURCE_OPTIONS.find((o) => o.value === value);
  return opt ? opt.label : value;
}

function _sourcePill(source) {
  // Pill colors:
  //   bracket_peers — good (the highest-quality default for tuned decks)
  //   claude        — good (LLM, but expensive)
  //   heuristic     — neutral (free baseline)
  if (source === "claude") return { cls: "pill good", text: "Claude analyst" };
  if (source === "bracket_peers")
    return { cls: "pill good", text: "Bracket-peers" };
  return { cls: "pill", text: "EDHREC heuristic" };
}

// Click a card thumbnail in the audit panel → full-size overlay.
// Pure JS overlay, no library — single img on top of a translucent
// scrim. Esc or click-outside closes. The full-size Scryfall variant
// is ~700×980 (200-400KB) so this fetch only fires on explicit click,
// not during scroll.
// Keep Tab inside an open overlay (WCAG 2.1.2). The card overlays are
// aria-modal dialogs drawn over the page; without this, Tab walked the
// controls BEHIND the scrim while the overlay stayed on top of them.
function _trapTabInside(container, e) {
  if (e.key !== "Tab") return;
  const focusables = Array.from(container.querySelectorAll(_FOCUSABLE_SEL))
    .filter((n) => n.offsetParent !== null);
  if (!focusables.length) {
    e.preventDefault();
    container.focus();
    return;
  }
  const first = focusables[0];
  const last = focusables[focusables.length - 1];
  const inside = container.contains(document.activeElement)
    && document.activeElement !== container;
  if (e.shiftKey) {
    if (!inside || document.activeElement === first) {
      e.preventDefault();
      last.focus();
    }
  } else if (!inside || document.activeElement === last) {
    e.preventDefault();
    first.focus();
  }
}

// Close an overlay left open by an earlier click through its own close
// routine, so its document-level key listener goes with it.
function _closePriorOverlay(id) {
  const prior = document.getElementById(id);
  if (!prior) return;
  if (typeof prior._closeOverlay === "function") prior._closeOverlay();
  else prior.remove();
}

function openCardImageOverlay(cardName) {
  _closePriorOverlay("_card-overlay");
  const opener = document.activeElement;
  const scrim = el(
    "div",
    {
      id: "_card-overlay",
      role: "dialog",
      "aria-modal": "true",
      "aria-label": `${cardName} card image`,
      tabindex: "-1",
      style: "position: fixed; inset: 0; background: rgba(0,0,0,0.7); "
           + "z-index: 1000; display: flex; align-items: center; "
           + "justify-content: center; cursor: pointer;",
    },
  );
  const img = el(
    "img",
    {
      src: cardImageUrl(cardName, "normal"),
      alt: cardName,
      style: "max-width: 90vw; max-height: 90vh; "
           + "border-radius: 8px; box-shadow: 0 4px 32px rgba(0,0,0,0.5);",
    },
  );
  scrim.appendChild(img);
  function close() {
    scrim.remove();
    document.removeEventListener("keydown", onKey);
    // Return focus to the thumbnail that opened the overlay.
    if (opener && document.contains(opener) && opener.focus) opener.focus();
  }
  function onKey(e) {
    if (e.key === "Escape") close();
    else _trapTabInside(scrim, e);
  }
  scrim._closeOverlay = close;
  scrim.addEventListener("click", close);
  document.addEventListener("keydown", onKey);
  document.body.appendChild(scrim);
  scrim.focus();
}

// FP-007 card-reference panel: fetch /api/card/<name> and show a richer
// overlay than openCardImageOverlay — image + oracle text, identity,
// commander legality, USD price, and printing. Backs the topbar "Cards"
// search box.
async function openCardReference(name) {
  name = (name || "").trim();
  if (!name) return;
  _closePriorOverlay("_card-ref-overlay");
  const opener = document.activeElement;
  const scrim = el("div", {
    id: "_card-ref-overlay",
    role: "dialog",
    "aria-modal": "true",
    "aria-label": `Card reference: ${name}`,
    tabindex: "-1",
    style: "position: fixed; inset: 0; background: rgba(0,0,0,0.7); "
         + "z-index: 1000; display: flex; align-items: center; "
         + "justify-content: center;",
  });
  const panel = el("div", {
    style: "background: var(--bg); border: 1px solid var(--border); "
         + "border-radius: 8px; padding: 16px; max-width: 760px; "
         + "max-height: 88vh; overflow: auto; display: flex; gap: 16px; "
         + "box-shadow: 0 4px 32px rgba(0,0,0,0.5);",
  });
  panel.addEventListener("click", (e) => e.stopPropagation());  // clicks inside keep it open
  panel.appendChild(el("div", { class: "muted" }, `Looking up "${name}"...`));
  scrim.appendChild(panel);
  function close() {
    scrim.remove();
    document.removeEventListener("keydown", onKey);
    if (opener && document.contains(opener) && opener.focus) opener.focus();
  }
  function onKey(e) {
    if (e.key === "Escape") close();
    else _trapTabInside(scrim, e);
  }
  scrim._closeOverlay = close;
  scrim.addEventListener("click", close);
  document.addEventListener("keydown", onKey);
  document.body.appendChild(scrim);
  scrim.focus();

  try {
    const resp = await fetch(`/api/card/${encodeURIComponent(name)}`);
    panel.innerHTML = "";
    if (resp.status === 404) {
      panel.appendChild(el("p", {}, `No card found for "${name}".`));
      return;
    }
    if (!resp.ok) {
      panel.appendChild(el("p", {}, `Lookup failed (HTTP ${resp.status}).`));
      return;
    }
    const c = await resp.json();
    // Left: image. Right: details.
    panel.appendChild(el("img", {
      src: cardImageUrl(c.name, "normal"), alt: c.name,
      style: "width: 240px; height: auto; border-radius: 8px; flex: 0 0 auto;",
    }));
    const info = el("div", { style: "flex: 1 1 auto; min-width: 260px;" });
    info.appendChild(el("h2", { style: "margin: 0 0 2px;" }, c.name || name));
    const sub = [c.mana_cost, c.type_line].filter(Boolean).join("  -  ");
    if (sub) info.appendChild(el("div", { class: "muted", style: "margin-bottom: 8px;" }, sub));
    if (c.oracle_text) {
      info.appendChild(el("div", {
        style: "white-space: pre-wrap; font-size: 13px; line-height: 1.4; "
             + "margin-bottom: 10px;",
      }, c.oracle_text));
    }
    const ci = (c.color_identity && c.color_identity.length)
      ? c.color_identity.join("") : "Colorless";
    const facts = [
      `Color identity: ${ci}`,
      `Commander: ${c.commander_legal ? "legal" : "not legal"}`,
      c.price_usd != null ? `Price: $${c.price_usd.toFixed(2)}` : "Price: n/a",
      (c.set || c.collector_number)
        ? `Printing: ${(c.set || "").toUpperCase()} #${c.collector_number || "?"}`
          + (c.rarity ? ` (${c.rarity})` : "")
        : null,
    ].filter(Boolean);
    const ul = el("ul", { style: "list-style: none; padding: 0; margin: 0; "
                                + "font-size: 13px;" });
    for (const f of facts) ul.appendChild(el("li", {}, f));
    info.appendChild(ul);
    panel.appendChild(info);
  } catch (e) {
    panel.innerHTML = "";
    panel.appendChild(el("p", {}, `Lookup error: ${e.message}`));
  }
}

// Build a card-image URL that goes through the local server-side
// disk cache instead of hammering Scryfall on every render.
//
// Pre-2026-05-19, this returned the raw Scryfall
// ``/cards/named?format=image`` redirect URL. Each <img> tag in a
// 30-40 card advisor output then fired a Scryfall round-trip + a
// follow-redirect to the CDN. The cascade stalled Chrome for 30-60s
// during live smoke testing on 2026-05-16 — even with
// ``loading="lazy"`` deferring the fetch until the row scrolled into
// view, the burst-when-scrolling kept locking the renderer.
//
// Now the browser only ever talks to ``/api/card_image/<size>/<name>``
// on this server. The route caches Scryfall fetches to disk under
// ``<mtg_cards>/images/<size>/<slug>`` so the second view of any deck
// reuses bytes from local disk with no Scryfall traffic at all.
// The response carries
// ``Cache-Control: public, max-age=604800, immutable`` so the browser
// caches aggressively too; printings are immutable per Scryfall.
//
// FP-008 substrate from STATUS.md — card images alongside oracle
// text in the suggestions panel.
function cardImageUrl(name, size) {
  size = size || "small";
  return `/api/card_image/${encodeURIComponent(size)}/${encodeURIComponent(name)}`;
}

// Per-card source badge for the "Cards to add" rows. The audit
// payload now carries a ``source`` string per rec; when match_pct
// is null (manabase essentials, vanilla Claude recs with no peer
// data), we render a compact badge here in place of the misleading
// "0%" pill that used to leak through. Bracket-peers and EDHREC
// heuristic recs DO have a numeric match_pct so they keep the
// percentage pill; we only fall back to a badge when match_pct is
// null. Returns null when no badge should render (the caller then
// shows the numeric pill instead).
//
// Keep the values in sync with evidence.source strings emitted by:
//   - _advisor_manabase    → "manabase_essentials" / "tribal_essentials"
//   - _advisor_claude      → "claude"
//   - _advisor_bracket_peers → "bracket_peers"
//   - _advisor_heuristic   → "edhrec.high_synergy" / "edhrec.top_cards" / "edhrec.absence"
function _perCardSourceBadge(source) {
  if (!source) return null;
  if (source === "manabase_essentials") {
    return {
      cls: "verdict pending",
      text: "Manabase",
      title: "Curated color-fixing essential - no inclusion% data applies",
    };
  }
  if (source === "tribal_essentials") {
    return {
      cls: "verdict pending",
      text: "Tribal",
      title: "Tribal-essential land (e.g. Cavern of Souls) for this deck's tribe",
    };
  }
  if (source === "claude") {
    return {
      cls: "verdict pending",
      text: "Claude",
      title: "Recommended by Claude analyst - no statistical signal score",
    };
  }
  // EDHREC heuristic / bracket_peers DO carry a numeric match_pct,
  // so we don't need a fallback badge for them. Caller renders the
  // percentage pill in that case.
  return null;
}

const _CLAUDE_MODEL_OPTIONS = [
  { value: "claude-haiku-4-5", label: "Haiku 4.5 (cheap, ~3-5x less than Sonnet)" },
  { value: "claude-sonnet-4-5", label: "Sonnet 4.5 (default, balanced)" },
  { value: "claude-opus-4-5", label: "Opus 4.5 (deepest reasoning, $$$)" },
];

const _FALLBACK_CLAUDE_MODEL = "claude-sonnet-4-5";

// Settings saved server-side (GET /api/config, redacted). Loaded once at
// startup and again whenever the Settings dialog saves, so the two
// settings the page can honour take effect:
//   model           - the Claude model an audit uses when this browser
//                     has not picked one in the audit panel;
//   default_bracket - the bracket preselected in the Add-deck dialog.
let _serverConfig = {};

function loadServerConfig() {
  return fetch("/api/config")
    .then((r) => (r.ok ? r.json() : {}))
    .then((cfg) => { _serverConfig = (cfg && typeof cfg === "object") ? cfg : {}; })
    .catch(() => { /* keep whatever was loaded before */ });
}

// The model a Claude audit runs with: the one picked in the audit panel
// of this browser, else the "Curator model" saved in Settings, else the
// built-in default. The Settings value used to be stored and never read.
function getClaudeModel() {
  let picked = "";
  try { picked = localStorage.getItem(_CLAUDE_MODEL_KEY) || ""; }
  catch (_e) { picked = ""; }
  return picked
    || String(_serverConfig.model || "").trim()
    || _FALLBACK_CLAUDE_MODEL;
}
function setClaudeModel(m) {
  try { localStorage.setItem(_CLAUDE_MODEL_KEY, m); }
  catch (_e) { /* ignore */ }
}

function getAuditLLMPref() {
  // Returns one of "heuristic" | "bracket_peers" | "claude".
  // Unknown values (legacy or corrupt localStorage) fall back to
  // heuristic so a bad write can't lock the user out of the audit.
  let stored;
  try { stored = localStorage.getItem(_LLM_PREF_KEY) || "heuristic"; }
  catch (_e) { return "heuristic"; }
  const valid = _AUDIT_SOURCE_OPTIONS.map((o) => o.value);
  return valid.includes(stored) ? stored : "heuristic";
}

// Auto-audit-on-dashboard-load preference. Default true: most users
// want to see a fast heuristic audit immediately rather than hunt
// for the "Run audit" button. Power users on slow networks can
// disable via the topbar checkbox (or by setting the localStorage
// key directly to "0"). Tier-2 issue #2.2 from the 2026-05-13
// ranked list — the streaming-audit infrastructure makes this
// cheap enough to enable by default since heuristic returns in
// ~100ms-1s.
const _AUTO_AUDIT_KEY = "auto_audit_on_dashboard_load";
function getAutoAuditPref() {
  try {
    const v = localStorage.getItem(_AUTO_AUDIT_KEY);
    // null = first-time user → default on. Explicit "0" → off.
    return v === null ? true : v !== "0";
  } catch (_e) { return true; }
}
function setAutoAuditPref(enabled) {
  try {
    localStorage.setItem(_AUTO_AUDIT_KEY, enabled ? "1" : "0");
  } catch (_e) { /* ignore */ }
}

function setAuditLLMPref(v) {
  try { localStorage.setItem(_LLM_PREF_KEY, v); } catch (_e) { /* ignore */ }
}
// FP-011: the BYO key moved server-side (config.json via Settings).
// Clear any legacy plaintext key a prior version stored in this browser
// so it doesn't linger. Invoked once at module load below.
function clearLegacyAnthropicKey() {
  try { localStorage.removeItem(_ANTHROPIC_KEY); }
  catch (_e) { /* ignore */ }
}
clearLegacyAnthropicKey();

// Whitelist of valid audit source values. Must mirror the server-side
// validation in routes_audit.py and _AUDIT_SOURCE_OPTIONS above.
// Anything not in this set is treated as no-override so the user's
// stored preference applies. Belt-and-suspenders against the kind of
// bug discovered 2026-05-15: ``button.addEventListener("click",
// loadAdvise)`` passes the PointerEvent as the first positional arg,
// which serialized as "[object PointerEvent]" in the URL and made
// the server reject the audit. Even with the binding fixed (callers
// now wrap in `() => loadAdvise()`), the type check here keeps a
// future regression from reaching the server.
const _VALID_AUDIT_SOURCES = new Set(["heuristic", "claude", "bracket_peers"]);

async function loadAdvise(sourceOverride, opts) {
  // ``sourceOverride`` (optional) bypasses the user's stored
  // preference for THIS call only — used by the dashboard's
  // auto-kick (always forces "heuristic" since it runs without
  // a user click and shouldn't consume a Claude API quota), and
  // by the "Run with Claude" upgrade button (forces "claude").
  // When omitted, the user's stored preference applies as before.
  //
  // Defensive: only honor sourceOverride if it's a known-good string.
  // A DOM event (PointerEvent etc.) accidentally passed by a careless
  // binding is truthy but not a valid source — coerce to undefined so
  // the stored pref applies instead of letting "[object PointerEvent]"
  // reach the server.
  if (typeof sourceOverride !== "string"
      || !_VALID_AUDIT_SOURCES.has(sourceOverride)) {
    sourceOverride = undefined;
  }
  // ``opts.scroll`` (default false): bring the audit panel into view.
  // Only the buttons a user clicks pass it; the automatic audit on deck
  // load must not yank the page past the commander header. Same
  // defensive shape as above: only a literal ``true`` counts.
  const wantScroll = !!(opts && opts.scroll === true);
  if (!_activeDeckId) return;
  const sug = $("sug-panel");
  if (!sug) return;
  const sourceFinal = sourceOverride || getAuditLLMPref();
  // BYO key now lives server-side in config.json (set via the Settings
  // panel). We no longer prompt for or store it in the browser — the
  // audit endpoint resolves the key (header → config.json → env) itself
  // and, when Claude is requested with no key anywhere, falls back to
  // the heuristic and surfaces a "set your key in Settings" warning.
  // ``keyFinal`` stays as an optional ephemeral header override that
  // nothing sets by default.
  const keyFinal = "";

  // Restore the panel header (renderSuggestions strips children
  // beyond the <h3>; we want the header back when re-rendering).
  sug.innerHTML = "";
  // Tag the panel with the deck it audits: a dashboard rebuild for the
  // same deck carries a tagged panel across instead of destroying it
  // (see _stashAuditPanel). A fresh run describes the current list.
  sug._auditDeckId = _activeDeckId;
  sug._auditStale = false;
  sug.appendChild(el("h3", {}, "Audit - full proposed deck"));
  let statusMsg;
  if (sourceFinal === "claude") {
    statusMsg = "Generating ideal deck via Claude analyst (10-30s, "
              + "hits EDHREC + Anthropic)...";
  } else if (sourceFinal === "bracket_peers") {
    statusMsg = "Generating ideal deck from top-5 Moxfield decks at "
              + "this bracket (10-20s, hits Moxfield + Scryfall)...";
  } else {
    statusMsg = "Generating ideal deck (5-15s, hits EDHREC live)...";
  }
  sug.appendChild(el("p", { class: "muted", role: "status" }, statusMsg));
  // On a click, scroll the audit panel into view so the user sees the
  // 'Generating' status, not just an unresponsive Run audit button.
  if (wantScroll) sug.scrollIntoView({ behavior: "smooth", block: "start" });
  // Filename [Bn] tag, else the bracket the dashboard tile shows.
  const auditBracket = _bracketOfActiveDeck();
  // Cancel any previous in-flight audit stream. Without this, a
  // user who re-runs the audit (or switches decks) leaves the
  // previous Claude call running on the server — wasting tokens
  // and racing the new request's render.
  if (_auditAbortController) {
    try { _auditAbortController.abort(); } catch (_e) { /* ignore */ }
  }
  _auditAbortController = new AbortController();
  const auditSignal = _auditAbortController.signal;
  // Pin the deck this audit was kicked off for. If the user switches
  // decks mid-stream, the late ``complete`` event for the previous
  // deck shouldn't clobber the current panel.
  const auditDeckId = _activeDeckId;
  try {
    // Stream phases from /api/audit/stream so the user sees
    // intermediate progress (diagnosis → manabase → primary →
    // complete) rather than staring at "Generating…" for 6-8s
    // while Claude runs. The complete event carries the same
    // payload shape as the legacy /api/audit, so renderAuditResult
    // works unchanged once the final event arrives.
    let url =
      `/api/audit/stream?deck=${encodeURIComponent(auditDeckId)}`
      + `&bracket=${auditBracket}`
      + `&source=${encodeURIComponent(sourceFinal)}`;
    if (sourceFinal === "claude") {
      url += `&model=${encodeURIComponent(getClaudeModel())}`;
    }
    if (getBudgetPref()) {
      url += `&budget=1`;
    }
    if (getOwnedOnlyPref()) {
      url += `&owned_only=1`;
    }
    // Adaptive change budget: cap the audit's recommendation lists to
    // the selected tier ("auto" = let the server resolve the tier from
    // the deck's health score). Empty pref = no param = no capping.
    const modePref = getAuditModePref();
    if (modePref) {
      url += `&mode=${encodeURIComponent(modePref)}`;
    }
    const headers = {};
    if (keyFinal) headers["X-Anthropic-API-Key"] = keyFinal;
    // EventSource doesn't support custom headers (the BYO Claude
    // key case needs X-Anthropic-API-Key) so we use fetch + a
    // manual SSE reader. ``streamAuditEvents`` returns an async
    // iterator of ``{event, data}`` pairs.
    const completeBody = await streamAuditEvents(url, headers, {
      signal: auditSignal,
      onDiagnosis: (d) => updateAuditProgress(sug, "diagnosis", d, sourceFinal),
      onManabase: (m) => updateAuditProgress(sug, "manabase", m, sourceFinal),
      onPrimary: (p) => updateAuditProgress(sug, "primary", p, sourceFinal),
    });
    // If the user switched decks while we were streaming, the
    // current ``_activeDeckId`` differs from what we kicked off
    // with — drop the result silently rather than clobbering the
    // now-correct panel.
    if (_activeDeckId !== auditDeckId) return;
    _lastAuditProposed = completeBody.proposed_text || null;
    _lastAuditManifest = {
      deck_id: _activeDeckId,
      bracket: auditBracket,
      audit_version: completeBody.audit_version
        || (completeBody.source === "claude" ? "v3-claude" : "v3"),
      source: completeBody.source || "heuristic",
      added: (completeBody.added || []).map((a) => ({
        card: a.card,
        rationale: a.rationale || "",
        match_pct: a.match_pct,
        price_usd: a.price_usd,
      })),
      removed: (completeBody.removed || []).map((r) => ({
        card: r.card,
        rationale: r.rationale || "",
      })),
      diagnosis: completeBody.diagnosis || "",
      weakness_signals: completeBody.weakness_signals || [],
      // Post-swap deck price snapshot from the audit response.
      // Prefer proposed_price_usd (the price the user is about to
      // commit if they Save iteration); fall back to
      // original_price_usd when the audit produced no swap (heuristic
      // mode often leaves proposed null). Either flows through to
      // save_iteration as total_price_usd so the cost-over-time
      // series tracks what was actually persisted.
      total_price_usd: completeBody.proposed_price_usd != null
        ? completeBody.proposed_price_usd
        : completeBody.original_price_usd,
      price_partial: !!completeBody.price_partial,
    };
    renderAuditResult(sug, completeBody);
  } catch (e) {
    // AbortError = user switched decks or re-ran the audit; the
    // previous stream's failure isn't an actual error worth
    // showing. The replacement audit (or a different panel) has
    // already taken over the DOM.
    if (e && e.name === "AbortError") return;
    sug.innerHTML = "";
    sug.appendChild(el("h3", {}, "Audit"));
    sug.appendChild(el("p", { class: "muted" }, `Audit failed: ${e.message}`));
  }
}


function renderAuditBackendRow(body) {
  const row = el("div", { class: "audit-backend-row",
    style: "display: flex; gap: 8px; align-items: center; "
         + "flex-wrap: wrap; margin: 4px 0 10px;" });
  // Source pill — shows what actually ran (independent of the
  // *requested* backend, so a silent fallback to heuristic is visible).
  const source = body.source || "heuristic";
  const pill = _sourcePill(source);
  // Disclose peer-enrichment when Claude actually shipped bracket-peer
  // references in its prompt. Lets users tell "Claude saw 5 tuned
  // same-bracket decks" apart from "Claude only had EDHREC averages."
  const peerRefs = body.bracket_peer_ref_count || 0;
  const pillText = (source === "claude" && peerRefs > 0)
    ? `${pill.text} (${peerRefs} peer ref${peerRefs === 1 ? "" : "s"})`
    : pill.text;
  const pillEl = el("span", { class: pill.cls }, pillText);
  if (source === "claude" && peerRefs > 0) {
    pillEl.title = `Claude's prompt included ${peerRefs} top-liked `
      + `Moxfield deck${peerRefs === 1 ? "" : "s"} at this bracket as `
      + `archetype-specific reference data.`;
  }
  row.appendChild(pillEl);

  // Requested-vs-actual disclosure: when the user asked for X but
  // got Y (e.g. bracket_peers found no references → fell back to
  // heuristic), show a small note next to the pill. The full reason
  // is also surfaced as body.warning above the diff list.
  const requested = body.requested_source || body.requested_llm;
  if (requested && requested !== source) {
    row.appendChild(el(
      "span",
      { class: "muted", style: "font-size: 11px;" },
      `(requested ${requested})`,
    ));
  }

  // "Run with Claude" upgrade button — only when the current result
  // is a non-Claude source. The auto-kick on dashboard load runs
  // heuristic (since it can't consume a Claude API quota
  // unilaterally), so this is the path the user takes to upgrade
  // the result with the better backend. Tier-2 issue #2.2.
  if (source !== "claude") {
    const upgradeBtn = el(
      "button",
      {
        class: "advise-btn",
        style: "padding: 4px 10px; font-size: 12px;",
        title: "Re-run this audit with the Claude analyst "
             + "(slower, ~6-8s; needs an Anthropic API key).",
      },
      "Run with Claude",
    );
    upgradeBtn.addEventListener("click", () => loadAdvise("claude", { scroll: true }));
    row.appendChild(upgradeBtn);
  }

  // Selector — switch backend for the *next* audit. This run already
  // produced `body`; rerunning with the new pref re-fetches.
  const selectLabel = el("label",
    { style: "font-size: 12px; display: flex; gap: 4px; "
           + "align-items: center;" });
  selectLabel.appendChild(document.createTextNode("Source:"));
  const selector = el("select",
    { style: "font-size: 12px; padding: 2px 6px;" });
  const currentPref = getAuditLLMPref();
  for (const opt of _AUDIT_SOURCE_OPTIONS) {
    const o = el("option", { value: opt.value }, opt.label);
    if (opt.value === currentPref) o.selected = true;
    selector.appendChild(o);
  }
  selector.addEventListener("change", () => {
    setAuditLLMPref(selector.value);
  });
  selectLabel.appendChild(selector);
  row.appendChild(selectLabel);

  // Mode selector — adaptive change budget for the *next* audit.
  // "Auto" uses the server's health-derived suggestion (rendered next
  // to the health-grade tile as "suggested mode: ..."). Label-wrapped
  // like the Source select so the control has an accessible name
  // (PR #36 conventions).
  const modeLabel = el("label",
    { style: "font-size: 12px; display: flex; gap: 4px; "
           + "align-items: center;",
      title: "How many changes the audit may propose. Auto sizes the "
           + "budget from the deck's 0-100 health score (>=75 keep, "
           + "55-74 polish, 35-54 overhaul, <35 rebuild). The score "
           + "only sizes the budget - the A/B sim still decides what "
           + "stays. Default: no cap (previous behavior)." });
  modeLabel.appendChild(document.createTextNode("Mode:"));
  const modeSelect = el("select",
    { style: "font-size: 12px; padding: 2px 6px;" });
  const currentMode = getAuditModePref();
  const suggested = body.suggested_mode;
  for (const opt of _AUDIT_MODE_OPTIONS) {
    let label = opt.label;
    // Fold the live suggestion into the Auto option's label so the
    // user can see what Auto would do before picking it.
    if (opt.value === "auto" && suggested && !suggested.fallback) {
      label = `Auto - suggested: ${suggested.mode} `
            + `(health ${suggested.health_score}/100)`;
    }
    const o = el("option", { value: opt.value }, label);
    if (opt.value === currentMode) o.selected = true;
    modeSelect.appendChild(o);
  }
  modeSelect.addEventListener("change", () => {
    setAuditModePref(modeSelect.value);
  });
  modeLabel.appendChild(modeSelect);
  row.appendChild(modeLabel);

  // Model dropdown - only meaningful when Claude is selected, but
  // always visible so users discover it. Label-wrapped like Source and
  // Mode so it has an accessible name (it used to be a bare select).
  // Shows the model an audit would use now: this browser's pick, else
  // the "Curator model" from Settings (listed as an extra option when
  // it is not one of the built-in three).
  const modelLabel = el("label",
    { style: "font-size: 12px; display: flex; gap: 4px; "
           + "align-items: center;",
      title: "Claude model for the Claude analyst. Picking one here "
           + "applies to this browser and overrides the Curator model "
           + "saved in Settings." });
  modelLabel.appendChild(document.createTextNode("Model:"));
  const modelSelect = el("select",
    { style: "font-size: 12px; padding: 2px 6px;" });
  const currentModel = getClaudeModel();
  const modelOptions = _CLAUDE_MODEL_OPTIONS.some((o) => o.value === currentModel)
    ? _CLAUDE_MODEL_OPTIONS
    : [{ value: currentModel, label: `${currentModel} (from Settings)` },
       ..._CLAUDE_MODEL_OPTIONS];
  for (const opt of modelOptions) {
    const o = el("option", { value: opt.value }, opt.label);
    if (opt.value === currentModel) o.selected = true;
    modelSelect.appendChild(o);
  }
  modelSelect.addEventListener("change", () => {
    setClaudeModel(modelSelect.value);
  });
  modelLabel.appendChild(modelSelect);
  row.appendChild(modelLabel);

  // Budget toggle — skips ABU duals + fetches from the manabase
  // safety net for users who explicitly opted out of $200+ cards.
  // Shocks + bond lands + utility fixers still surface.
  const budgetLabel = el("label",
    { style: "font-size: 12px; display: flex; gap: 4px; "
           + "align-items: center;",
      title: "Skip $200+ ABU duals + $25-60 fetch lands. "
           + "Shocks, bond lands, and utility fixers still recommended." });
  const budgetBox = el("input", { type: "checkbox" });
  budgetBox.checked = getBudgetPref();
  budgetBox.addEventListener("change", () => {
    setBudgetPref(budgetBox.checked);
  });
  budgetLabel.appendChild(budgetBox);
  budgetLabel.appendChild(document.createTextNode(" Budget mode"));
  row.appendChild(budgetLabel);

  // Owned-only toggle — drops adds outside the registered collection
  // (Settings → Card collection) from the *next* audit. Mirrors the
  // Budget-mode checkbox pattern: localStorage pref, re-run to apply.
  // Unchecked with a collection registered still badges unowned adds.
  const ownedLabel = el("label",
    { style: "font-size: 12px; display: flex; gap: 4px; "
           + "align-items: center;",
      title: "Only recommend cards in your registered collection "
           + "(Settings, Card collection). Basic lands always count "
           + "as owned. No effect until a collection is registered." });
  const ownedBox = el("input", { type: "checkbox" });
  ownedBox.checked = getOwnedOnlyPref();
  ownedBox.addEventListener("change", () => {
    setOwnedOnlyPref(ownedBox.checked);
  });
  ownedLabel.appendChild(ownedBox);
  ownedLabel.appendChild(document.createTextNode(" Owned only"));
  row.appendChild(ownedLabel);

  // Manage-key button — opens the unified Settings panel. FP-011: the
  // Anthropic key is stored server-side (config.json) and set in ONE
  // place (Settings), instead of a separate plaintext copy per browser.
  // The audit endpoint resolves the key header → config.json → env, so
  // whatever you save in Settings drives Claude audits.
  const keyBtn = el("button",
    { class: "advise-btn", style: "padding: 4px 10px; font-size: 12px;",
      title: "Set or replace your Anthropic API key in Settings." },
    "Set API key...",
  );
  keyBtn.addEventListener("click", () => {
    const settingsBtn = document.getElementById("btn-settings");
    if (settingsBtn) settingsBtn.click();
  });
  // Reflect whether a key is already configured server-side, so the
  // button reads "✓ (Settings)" once one is set.
  fetch("/api/config")
    .then((r) => r.json())
    .then((cfg) => {
      if (cfg && cfg.anthropic_api_key_set) {
        keyBtn.textContent = "API key OK (Settings)";
      }
    })
    .catch(() => { /* leave default label */ });
  row.appendChild(keyBtn);
  return row;
}


// FP-015 whole-deck verdict + bubble cards. Renders only when the
// server shipped deck_score (COMMANDER_BUILDER_CARD_SCORE on). The
// verdict answers "should you change anything at all" BEFORE the rec
// lists below push swaps: keep = 0-2 changes, polish = 2-5,
// overhaul = fix structure first (FP-002's finding). Bubble cards are
// the deck's easiest replacements, best-first, capped at 5 here.
function renderDeckVerdict(ds, bubbles) {
  const wrap = el("div", { class: "deck-verdict" });
  const cls = ds.verdict === "keep" ? "dv-keep"
    : ds.verdict === "overhaul" ? "dv-overhaul" : "dv-polish";
  const label = (ds.verdict || "polish").toUpperCase();
  wrap.appendChild(el("span", { class: `pill ${cls}` },
    `${label} - ${Math.round(ds.total)}/100`));
  const budget = ds.change_budget || [0, 0];
  wrap.appendChild(el("span", { class: "muted", style: "margin-left: 8px;" },
    ds.verdict === "overhaul"
      ? "fix structure (roles / manabase) before swapping cards"
      : `worth proposing ${budget[0]}-${budget[1]} changes`));
  if (ds.explanations && ds.explanations.length) {
    const det = el("details", { class: "dv-details" });
    det.appendChild(el("summary", { class: "muted" }, "why this verdict"));
    const ul = el("ul", { class: "muted", style: "font-size: 12px;" });
    for (const line of ds.explanations) ul.appendChild(el("li", {}, line));
    det.appendChild(ul);
    wrap.appendChild(det);
  }
  if (bubbles && bubbles.length) {
    wrap.appendChild(el("p", { class: "muted dv-bubble-head" },
      "On the bubble (easiest swaps first):"));
    const ul = el("ul", { class: "dv-bubbles" });
    for (const b of bubbles.slice(0, 5)) {
      let text = b.card;
      if (b.replacement && b.replacement.card)
        text += ` -> ${b.replacement.card}`;
      const meta = [];
      if (typeof b.cut_score === "number")
        meta.push(`cut ${Math.round(b.cut_score)}`);
      if (typeof b.support === "number")
        meta.push(`${Math.round(b.support * 100)}% of top decks`);
      ul.appendChild(el("li", {}, text, el(
        "span", { class: "muted", style: "margin-left: 6px; font-size: 12px;" },
        meta.length ? `(${meta.join(" - ")})` : "",
      )));
    }
    wrap.appendChild(ul);
  }
  return wrap;
}

// The "Refused by the deck rules" note of an audit payload, or null
// when nothing was refused. ``entries`` is ``skipped_for_rules``:
// [{card, action, reason, source}]. Plain ASCII, one line per entry,
// same wording as the text report ("x <action> <card> (<reason>)").
function renderSkippedForRules(entries) {
  const list = Array.isArray(entries) ? entries.filter((e) => e && e.card) : [];
  if (list.length === 0) return null;
  const block = el(
    "div",
    { class: "muted", style: "font-size: 12px; margin-top: 4px;",
      "data-audit-note": "skipped-rules" },
  );
  block.appendChild(el("p", { style: "margin: 0;" },
    `Refused by the deck rules (${list.length}):`));
  const ul = el("ul", { style: "margin: 2px 0 0; padding-left: 18px;" });
  for (const e of list) {
    const reason = e.reason ? ` (${e.reason})` : "";
    ul.appendChild(el("li", {}, `x ${e.action || "?"} ${e.card}${reason}`));
  }
  block.appendChild(ul);
  return block;
}

function renderAuditResult(container, body) {
  // Rebuild the panel — header + LLM toggle + source pill +
  // diagnosis + diff lists + "Use this list" + collapsible preview.
  container.innerHTML = "";
  container.appendChild(el("h3", {}, "Audit - full proposed deck"));
  // The deck file was saved while this audit was running or on screen.
  if (container._auditStale) container.appendChild(_auditStaleNote());

  // Backend toggle row: shows current source + lets the user switch
  // between EDHREC heuristic and Claude analyst (Moxfield audit prompt).
  container.appendChild(renderAuditBackendRow(body));

  if (body.warning) {
    container.appendChild(el(
      "p", { class: "pill bad", style: "display: inline-block;" },
      body.warning,
    ));
  }

  // Salt-warning banner — fires at B1/B2/B3 when the user's CURRENT
  // deck carries cards on EDHREC's salt list. The advisor's per-rec
  // salt annotations elsewhere in the panel handle the recommended
  // cards; this banner is the aggregate view: "your deck has N
  // salty picks at bracket B — consider cutting these." Hidden at
  // B4/B5 where salt is expected, or when the server didn't ship
  // the field (legacy clients / no salt data).
  if (body.salt_warning) {
    container.appendChild(renderSaltWarningBanner(body.salt_warning));
  }

  // FP-015 whole-deck verdict — rendered above the health tiles and
  // rec lists it qualifies. Absent (null) unless the server ran the
  // verdict pass.
  if (body.deck_score) {
    container.appendChild(
      renderDeckVerdict(body.deck_score, body.bubble_cards || []),
    );
  }

  // Deck-health tile row -- compact at-a-glance signals the advisor's
  // narrative diagnosis doesn't directly surface: MDFC count, spell
  // density, mana sinks, wincon-specific protection, self-mill
  // enablement. Each tile is clickable to expand a tooltip with the
  // contributing card names. Renders only when the server shipped a
  // deck_health payload (legacy clients without the field stay clean).
  // health_grade (when the server ships it) renders as the panel's
  // header: one letter grade aggregating the signals below it.
  if (body.deck_health) {
    container.appendChild(
      renderDeckHealthTiles(
        body.deck_health, body.health_grade, body.suggested_mode,
      ),
    );
  }

  // Infinite/win-combo + bracket-pressure assessment. Renders a red
  // banner when detected combos exceed the declared bracket, a collapsed
  // info panel when combos are present but legal, nothing when clean.
  if (body.combo_assessment) {
    container.appendChild(renderComboAssessment(body.combo_assessment));
  }

  if (body.diagnosis) {
    container.appendChild(el(
      "p", {}, el("span", { class: "muted" }, "Diagnosis: "),
      body.diagnosis,
    ));
  }
  if (body.weakness_signals && body.weakness_signals.length) {
    const ul = el("ul", { class: "muted", style: "font-size: 12px;" });
    for (const w of body.weakness_signals) ul.appendChild(el("li", {}, w));
    container.appendChild(ul);
  }

  // Counts headline.
  const headline = el(
    "p", {},
    `Proposed: ${body.main_count ?? "?"} mainboard cards `,
    el("span", { class: "pill good" }, `${body.added.length} added`),
    " ",
    el("span", { class: "pill bad" }, `${body.removed.length} removed`),
  );
  container.appendChild(headline);

  // Price-delta headline. Shows "$420 → $537 (+$117)" when the
  // audit produced any applied swaps. Null prices (Scryfall down /
  // all-digital deck) render as "—" with a tooltip explaining why.
  // Tier-2 backlog item: feeds the cost-evolution chart's per-swap
  // delta and lets budget-mode users see audit cost impact at a
  // glance.
  if (body.original_price_usd != null || body.proposed_price_usd != null) {
    const orig = body.original_price_usd;
    const prop = body.proposed_price_usd;
    const delta = body.price_delta_usd;
    const fmt = (v) => v == null ? "-" : `$${Number(v).toFixed(2)}`;
    // Sign, then the "$": "(+$117.00)" / "(-$12.50)".
    const deltaText = delta == null
      ? ""
      : (delta >= 0 ? `(+${fmt(delta)})` : `(-${fmt(-delta)})`);
    const deltaCls = delta == null
      ? "muted"
      : (delta > 5 ? "pill bad" : (delta < -5 ? "pill good" : "muted"));
    const priceP = el(
      "p", { style: "margin: 4px 0 6px; font-size: 13px;" },
      el("span", { class: "muted" }, "Cost: "),
      `${fmt(orig)} -> ${fmt(prop)} `,
    );
    if (delta != null) {
      priceP.appendChild(el(
        "span",
        {
          class: deltaCls,
          style: "display: inline-block; padding: 1px 6px;",
          title:
            delta > 0 ? "Audit raises deck cost"
            : delta < 0 ? "Audit lowers deck cost"
            : "Audit is cost-neutral",
        },
        deltaText,
      ));
    }
    // Footnote when not all cards have prices — keeps the user
    // from misreading a partial total as authoritative. Compare
    // against the deck's ACTUAL mainboard count (99 single-commander,
    // 98 partners) rather than a hardcoded 99, else a fully-priced
    // partner deck shows a spurious "98 cards priced" footnote.
    const origN = body.n_priced_cards_original ?? 0;
    const propN = body.n_priced_cards_proposed ?? 0;
    const mainN = body.main_count ?? 99;
    // Since 2026-09-09 the backend also NAMES the unpriced cards and
    // flags price_partial; a short total is labeled partial here
    // rather than left to a card-count the user has to interpret.
    const unpricedNames = [
      ...(body.unpriced_cards_original || []),
      ...(body.unpriced_cards_proposed || []),
    ].map((u) => u.name);
    const uniqueUnpriced = [...new Set(unpricedNames)];
    if (body.price_partial || origN < mainN || propN < mainN) {
      const label = body.price_partial
        ? `(partial - ${uniqueUnpriced.length} unpriced: `
          + `${uniqueUnpriced.slice(0, 4).join(", ")}`
          + `${uniqueUnpriced.length > 4 ? ", ..." : ""})`
        : `(${Math.min(origN, propN)} cards priced)`;
      priceP.appendChild(el(
        "span",
        { class: "muted",
          style: "margin-left: 8px; font-size: 11px;",
          title: `${origN}/${propN} cards have Scryfall prices in `
               + `the original/proposed deck respectively.`
               + (uniqueUnpriced.length
                  ? ` Unpriced: ${uniqueUnpriced.join(", ")}.` : ""),
        },
        label,
      ));
    }
    container.appendChild(priceP);
  }

  // Hallucination summary — non-zero when the Claude analyst invented
  // card names that Scryfall doesn't recognize. Individual rows below
  // get a ⚠ pill; this gives an at-a-glance count.
  if (body.unknown_card_count && body.unknown_card_count > 0) {
    container.appendChild(el(
      "p", { class: "pill bad", style: "display: inline-block;" },
      `! ${body.unknown_card_count} card name`
      + (body.unknown_card_count === 1 ? "" : "s")
      + ` not in Scryfall - likely Claude hallucination`,
    ));
  }

  // Saturation-guard summary — when the deck already has enough cards
  // in a role bucket (ramp/draw/etc.) the advisor drops redundant adds.
  // Show the user what got filtered so a short list isn't mistaken for
  // "the advisor gave up". Grouped by role for readability.
  const skipped = body.skipped_for_saturation || [];
  if (skipped.length > 0) {
    // Group by role: { ramp: [{card,deck_count,threshold},...], draw: [...] }
    const byRole = {};
    for (const s of skipped) {
      const r = s.role || "other";
      if (!byRole[r]) byRole[r] = [];
      byRole[r].push(s);
    }
    const parts = Object.entries(byRole).map(([role, items]) => {
      // Every item in the same role bucket shares the same deck_count
      // and threshold; just read the first.
      const dc = items[0].deck_count;
      const th = items[0].threshold;
      return `${items.length} ${role} (you have ${dc}, threshold ${th})`;
    });
    const block = el(
      "p",
      { class: "muted", style: "font-size: 12px; margin-top: 4px;" },
      `Skipped ${skipped.length} redundant add`
      + (skipped.length === 1 ? "" : "s")
      + `: ${parts.join("; ")}.`,
    );
    // Tooltip lists the actual card names that got filtered so power
    // users can review without expanding the rec list.
    block.title = skipped.map((s) => `${s.card} (${s.role})`).join("\n");
    container.appendChild(block);
  }

  // Owned-only summary: adds dropped because they are not in the
  // registered collection. Same disclosure as the saturation block - a
  // short or empty add list must read as filtered, not as "the advisor
  // found nothing".
  const skippedOwn = body.skipped_for_ownership || [];
  if (skippedOwn.length > 0) {
    const names = skippedOwn.map((s) => (s && s.card) || String(s));
    const SHOWN = 6;
    const block = el(
      "p",
      { class: "muted", style: "font-size: 12px; margin-top: 4px;",
        "data-audit-note": "skipped-ownership" },
      `Skipped ${countNoun(skippedOwn.length, "add")} you do not own `
      + `(Owned only is on): ${names.slice(0, SHOWN).join(", ")}`
      + (names.length > SHOWN ? `, and ${names.length - SHOWN} more` : "")
      + ".",
    );
    block.title = skippedOwn
      .map((s) => (s && s.reason) ? `${s.card} (${s.reason})` : ((s && s.card) || String(s)))
      .join("\n");
    container.appendChild(block);
  }

  // Refused by the deck rules: recommendations the owner's standing
  // rules turned down (a cut of Sol Ring, a land or a protected card, an
  // add the deck already holds, ...). The text report prints the same
  // section; listed here in full so a shorter list reads as checked.
  const refused = renderSkippedForRules(body.skipped_for_rules);
  if (refused) container.appendChild(refused);

  // Change-budget disclosure: the server capped the add/cut lists to
  // the Mode in effect. Without this line a capped list looks complete.
  // "free" is the uncapped tier, so there is nothing to disclose.
  const listsCapped = !!body.curation_mode && body.curation_mode !== "free";
  if (listsCapped) {
    container.appendChild(el(
      "p",
      { class: "muted", style: "font-size: 12px; margin-top: 4px;",
        "data-audit-note": "curation-mode" },
      `Mode in effect: ${body.curation_mode}. The add and cut lists are `
      + "capped at that size, so there may be more changes than are "
      + "shown. Pick a larger Mode and re-run to see them.",
    ));
  }

  // Swaps the server refused because they would have replaced a spell
  // with a basic land.
  const refusedBasics = body.basic_for_spell_refused || [];
  if (refusedBasics.length > 0) {
    const describe = (r) => {
      if (typeof r === "string") return r;
      if (!r || typeof r !== "object") return String(r);
      const add = r.add || r.card || r.basic || "";
      const cut = r.cut || r.removed || r.spell || "";
      if (add && cut) return `${add} for ${cut}`;
      return add || cut || JSON.stringify(r);
    };
    container.appendChild(el(
      "p",
      { class: "muted", style: "font-size: 12px; margin-top: 4px;",
        "data-audit-note": "basic-for-spell" },
      `Refused ${countNoun(refusedBasics.length, "swap")} that would trade `
      + `a spell for a basic land: ${refusedBasics.map(describe).join("; ")}.`,
    ));
  }

  // Popular cards missing: in 60%+ of decks for this commander and not
  // in this deck. Always listed, whether or not the advisor also
  // recommends them (owner rule, 2026-12-29).
  //
  // "Is it in the suggested adds?" is answered from the add list this
  // payload actually carries, not only from the server's
  // in_recommendations flag: that flag is computed before the Mode cap
  // trims the list, so it could say "recommended" for a card the page
  // does not show under "Cards to add".
  const addedNames = new Set(
    (body.added || []).map((a) => String((a && a.card) || "").trim().toLowerCase()),
  );
  const popularMissing = body.popular_missing || [];
  if (popularMissing.length > 0) {
    const block = el("div", { class: "popular-missing", style: "margin-top: 8px;" });
    block.appendChild(el(
      "p", { class: "pill warn", style: "display: inline-block;" },
      `${popularMissing.length} popular card`
      + (popularMissing.length === 1 ? "" : "s")
      + ` missing (in 60%+ of decks for this commander)`,
    ));
    const list = el("ul", { style: "margin: 4px 0 0 18px; font-size: 13px;" });
    for (const p of popularMissing) {
      const notes = [];
      if (p.game_changer) notes.push("Game Changer");
      const inAdds = addedNames.has(String(p.card || "").trim().toLowerCase());
      if (!inAdds) {
        notes.push(p.why_not_recommended
          || (p.in_recommendations
            ? "not in the suggested adds: left out when the list was capped"
            : "not in the suggested adds"));
      }
      list.appendChild(el(
        "li", {},
        `${p.card}: ${Math.round(p.inclusion_pct)}% of decks, ${p.role || "unknown"}`
        + (notes.length ? ` (${notes.join("; ")})` : ""),
      ));
    }
    block.appendChild(list);
    container.appendChild(block);
  }

  // Sub-100 padding warning. When the source deck was short of legal
  // size, we top up with basic lands mirroring its color distribution
  // so Forge will load it. Tell the user that synthetic basics landed.
  if (body.basics_padded && body.basics_padded > 0) {
    const breakdown = body.basics_padded_breakdown || {};
    const parts = Object.entries(breakdown)
      .filter(([_, n]) => n > 0)
      .map(([name, n]) => `${n} ${name}`)
      .join(", ");
    container.appendChild(el(
      "p",
      { class: "muted", style: "font-size: 12px;" },
      `Source deck was sub-100; padded with `
      + (parts || `${body.basics_padded} basics`)
      + ` to reach a legal mainboard (100 minus commanders).`,
    ));
  }

  // "Use this list" button: drops the proposed text into the A/B
  // dialog so the user can preview / tweak it, run the sim, or write it
  // to the deck file with "Save list to deck".
  const useBtn = el("button", { class: "advise-btn" }, "Use this list (open editor)");
  const proposedText = body.proposed_text || null;
  if (!proposedText) {
    useBtn.disabled = true;
    useBtn.title = "This audit produced no proposed deck list.";
  }
  useBtn.addEventListener("click", () => {
    if (!proposedText) return;
    openProposeModal({ saveOnly: false }).then((opened) => {
      if (!opened) return;
      // openProposeModal pre-fills the textarea (deck file, or the list
      // of the last sim run); overwrite with the proposed text.
      $("propose-text").value = proposedText;
      _proposeCleanTexts.push(proposedText);
      // Keep a warning the open raised (unverified [B] tag) on screen.
      if ($("propose-status").className !== "status-warn") {
        setProposeStatus(
          "Proposed deck loaded. Run the A/B sim, or use Save list to "
          + "deck to write it to the deck file.",
        );
      }
    });
  });
  container.appendChild(useBtn);

  // "Save audit (no sim)" — persists the manifest as a pending row
  // so Phase 3 ML has data even when the user inspects the audit
  // and reverts before running an A/B sim. The verdict can be
  // promoted later via /api/iteration/<id> if the user changes their
  // mind. Composes with Save iteration on the propose-swap result
  // panel — same row, just no sim_report yet.
  const saveAuditBtn = el(
    "button",
    {
      class: "advise-btn",
      style: "margin-left: 8px; background: var(--bg); "
           + "border: 1px solid var(--border); color: var(--text);",
    },
    "Save audit to log (no sim)",
  );
  // role=status: "Saved audit #N" is announced, not only painted.
  const saveAuditStatus = el(
    "span", { class: "muted", style: "margin-left: 8px; font-size: 12px;",
              role: "status", "aria-live": "polite" },
  );
  saveAuditBtn.addEventListener("click", async () => {
    if (!_lastAuditManifest || _lastAuditManifest.deck_id !== _activeDeckId) {
      saveAuditStatus.textContent = "Run an audit first.";
      return;
    }
    saveAuditBtn.disabled = true;
    saveAuditStatus.textContent = "Saving...";
    const saveDeckId = _activeDeckId;
    const payload = {
      deck_id: saveDeckId,
      deck_name: deckDisplayName(saveDeckId),
      bracket: _lastAuditManifest.bracket || _DEFAULT_BRACKET,
      audit_version: _lastAuditManifest.audit_version || null,
      audit_manifest: {
        added: _lastAuditManifest.added,
        removed: _lastAuditManifest.removed,
        diagnosis: _lastAuditManifest.diagnosis,
        weakness_signals: _lastAuditManifest.weakness_signals,
      },
      sim_report: null,
      verdict: "pending",
      verdict_notes: "Audit-only save (no A/B sim run).",
      // Audit just ran (early-return above guarantees the manifest
      // matches the active deck), so its post-swap price is the
      // freshest signal. Fall back to the dashboard snapshot only
      // when the audit response omitted pricing fields.
      total_price_usd:
        _lastAuditManifest.total_price_usd != null
          ? _lastAuditManifest.total_price_usd
          : _lastDashboardPriceUsd,
      price_partial:
        _lastAuditManifest.total_price_usd != null
          ? !!_lastAuditManifest.price_partial
          : _lastDashboardPricePartial,
    };
    // Link to the previous row so the iteration graph has an edge. The
    // snapshot stays the on-disk deck (nothing was changed or simulated).
    const parentId = _latestIterationIdByDeck.get(saveDeckId);
    if (parentId != null) payload.parent_id = parentId;
    try {
      const resp = await fetch("/api/save_iteration", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const out = await resp.json();
      if (!resp.ok) {
        saveAuditStatus.textContent = `Error: ${out.error || resp.status}`;
        saveAuditBtn.disabled = false;
        return;
      }
      const total = (out.stats && out.stats.total) || "?";
      saveAuditStatus.textContent =
        `Saved audit #${out.id} (pending). knowledge_log: ${total} rows.`;
      _noteSavedIteration(saveDeckId, out.id);
      // Refresh so the new row appears in the iteration history. The
      // soft refresh carries THIS panel across the rebuild (it used to
      // delete the audit and this message, then auto-run a heuristic
      // audit in their place). No sidebar-row lookup: a filter that
      // hides the deck must not skip the refresh.
      if (_activeDeckId === saveDeckId) selectDeck(saveDeckId, null, { soft: true });
    } catch (e) {
      saveAuditStatus.textContent = `Network error: ${e.message}`;
      saveAuditBtn.disabled = false;
    }
  });
  container.appendChild(saveAuditBtn);
  container.appendChild(saveAuditStatus);

  // Adds list. Split into two visual buckets so the user sees at
  // a glance which recs are drop-in (in the proposed deck — safe
  // to ship to Forge) vs which are suggestions that need a manual
  // cut to absorb. The split is driven by the ``applied`` flag the
  // server now ships on every add entry; entries without the flag
  // (older payloads) default to applied=true so behavior is
  // unchanged for them.
  //
  // Why split rather than inline-tag? The two buckets ARE
  // semantically different — one set is part of an audit-applied
  // diff, the other is recommendation-only. Grouping makes that
  // distinction visually obvious without forcing the user to read
  // pills row-by-row.
  if (body.added.length) {
    const applied = body.added.filter(
      (a) => a.applied !== false,
    );
    const suggested = body.added.filter(
      (a) => a.applied === false,
    );

    // Helper to render one card row — shared between both buckets
    // so styling stays consistent.
    function renderAddRow(a, opts) {
      const dim = opts && opts.dim;
      const row = el(
        "li",
        {
          class: "iteration",
          style: dim ? "opacity: 0.78;" : "",
        },
      );
      // Verdict cell: percentage pill when the rec has a numeric
      // signal, otherwise a source-specific badge.
      if (typeof a.match_pct === "number") {
        row.appendChild(el(
          "span", { class: "verdict pending" }, `${a.match_pct}%`,
        ));
      } else {
        const badge = _perCardSourceBadge(a.source);
        if (badge) {
          const badgeEl = el("span", { class: badge.cls }, badge.text);
          if (badge.title) badgeEl.title = badge.title;
          row.appendChild(badgeEl);
        } else {
          row.appendChild(el("span", { class: "verdict pending" }, "-"));
        }
      }
      const wrap = el("div");
      const nameDiv = el("div", { class: "name" }, a.card);
      if (a.name_known === false) {
        nameDiv.appendChild(el(
          "span",
          {
            class: "pill bad",
            style: "margin-left: 6px; font-size: 11px;",
            title: "Not found in Scryfall - likely a hallucinated card name",
          },
          "! not in Scryfall",
        ));
      }
      // Ownership pill — only on an EXPLICIT owned === false (the
      // advisor's flag mode annotates every add when a collection is
      // registered; absent/null means the feature isn't in use, so
      // legacy payloads and collection-less users see no pill).
      // "warn" not "bad": an unowned card is a purchase decision,
      // not an error like a hallucinated name.
      if (a.owned === false) {
        nameDiv.appendChild(el(
          "span",
          {
            class: "pill warn",
            style: "margin-left: 6px; font-size: 11px;",
            title: "Not in your registered collection (Settings, "
                 + "Card collection). Check 'Owned only' to hide "
                 + "cards you don't own.",
          },
          "not owned",
        ));
      }
      // EDHREC salt-score pill — surfaces when a rec is in the
      // top-100 saltiest cards (Cyclonic Rift, Smothering Tithe,
      // Rhystic Study, Stasis, ...). The pill's color escalates
      // with the score; B1-B3 users see this as a "are you sure?"
      // signal when the audit recommends a high-salt card.
      if (typeof a.salt === "number" && a.salt >= 2.0) {
        // Salt score 2.0-2.4 = warn (yellowish), 2.5+ = bad (red).
        const cls = a.salt >= 2.5 ? "pill bad" : "pill warn";
        nameDiv.appendChild(el(
          "span",
          {
            class: cls,
            style: "margin-left: 6px; font-size: 11px;",
            title: `EDHREC salt score ${a.salt.toFixed(2)}/5.0. `
                 + `Top-100 saltiest cards are often unpopular with `
                 + `opponents at lower brackets - consider whether `
                 + `your playgroup is okay with this pick.`,
          },
          `salt ${a.salt.toFixed(1)}`,
        ));
      }
      wrap.appendChild(nameDiv);
      if (a.rationale) {
        wrap.appendChild(el("div", { class: "muted" }, a.rationale));
      }
      row.appendChild(wrap);
      // Thumbnail + price share the row's third grid cell. As separate
      // children they made four cells in the three-column .iteration
      // grid, which pushed every price onto a line of its own.
      const rowEnd = el("span", { class: "add-row-end" });
      // Card thumbnail (FP-008). Only render for recs we expect
      // Scryfall to know about; ``name_known === false`` means the
      // validator already confirmed Scryfall doesn't have the
      // card. ``loading="lazy"`` defers the fetch until the row
      // scrolls into view — a 30-card audit panel doesn't fire
      // 30 simultaneous HTTPS round-trips. ``decoding="async"``
      // keeps image decoding off the main thread so the panel
      // scrolls smoothly even on slow hardware.
      if (a.name_known !== false) {
        const thumb = el(
          "img",
          {
            src: cardImageUrl(a.card, "small"),
            loading: "lazy",
            decoding: "async",
            alt: `${a.card} - view full size`,
            title: `${a.card} - click to view full size`,
            // Keyboard access (WCAG 2.1.1): the thumbnail is an
            // interactive control, not just decoration.
            tabindex: "0",
            role: "button",
            style: "width: 60px; height: 84px; "
                 + "border-radius: 3px; "
                 + "object-fit: cover; cursor: pointer; "
                 + "margin-left: 8px;",
          },
        );
        // Click to expand to a modal-ish overlay with the full
        // image. Keeps the row compact while still letting users
        // read the card text without leaving the audit panel.
        thumb.addEventListener("click", () => openCardImageOverlay(a.card));
        thumb.addEventListener("keydown", (e) => {
          if (e.key === "Enter" || e.key === " ") {
            e.preventDefault();
            openCardImageOverlay(a.card);
          }
        });
        rowEnd.appendChild(thumb);
      }
      rowEnd.appendChild(el(
        "span", { class: "delta" },
        a.price_usd != null ? `$${Number(a.price_usd).toFixed(2)}` : "",
      ));
      row.appendChild(rowEnd);
      return row;
    }

    if (applied.length) {
      container.appendChild(el(
        "h4", { style: "margin-top: 14px;" },
        `Cards to add (${applied.length} in proposed deck)`,
      ));
      const ul = el("ul", { class: "iteration-list" });
      for (const a of applied) ul.appendChild(renderAddRow(a, { dim: false }));
      container.appendChild(ul);
    }

    if (suggested.length) {
      container.appendChild(el(
        "h4",
        {
          style: "margin-top: 14px; color: var(--muted, #888);",
          title: "These recs aren't in the proposed deck text because "
               + "the auditor couldn't find a high-confidence cut to "
               + "balance them. Use 'Run with Claude' for a fuller swap "
               + "list, or cherry-pick what you want and choose cuts "
               + "manually.",
        },
        `Also suggested (${suggested.length} - needs manual cut)`,
      ));
      const note = el(
        "p",
        { class: "muted", style: "font-size: 12px; margin: 0 0 6px;" },
        "Strong recommendations the auto-balancer couldn't fit. "
        + "Add to your deck manually + pick a cut yourself.",
      );
      container.appendChild(note);
      const ul = el("ul", { class: "iteration-list" });
      for (const a of suggested) ul.appendChild(renderAddRow(a, { dim: true }));
      container.appendChild(ul);
    }
  }

  // Removed list.
  if (body.removed.length) {
    container.appendChild(el(
      "h4", { style: "margin-top: 14px;" }, "Cards to cut",
    ));
    // Build a case-folded set of protected card names so the
    // cuts-list renderer can badge them with a 🔒 pill. Protected
    // cards live in the .dck file's [metadata] Protect= entries
    // (read server-side, shipped in body.protected_cards) and tell
    // the user "the curator won't act on this even if the advisor
    // suggested it." Empty set when no protection is configured.
    const protectedSet = new Set(
      (body.protected_cards || []).map((n) => (n || "").toLowerCase()),
    );
    const ul = el("ul", { class: "iteration-list" });
    for (const r of body.removed) {
      const isProtected = protectedSet.has((r.card || "").toLowerCase());
      const row = el("li", {
        class: "iteration",
        style: isProtected ? "opacity: 0.55;" : "",
      });
      row.appendChild(el("span", { class: "verdict reverted" }, "cut"));
      const wrap = el("div");
      const nameDiv = el("div", { class: "name" }, r.card);
      if (isProtected) {
        nameDiv.appendChild(el(
          "span",
          {
            class: "pill",
            style: "margin-left: 6px; font-size: 11px; "
                 + "background: rgba(96, 165, 250, 0.15); "
                 + "color: #60a5fa; border: 1px solid #60a5fa; "
                 + "padding: 1px 6px; border-radius: 4px; "
                 + "font-weight: 600;",
            title: "Protected by [metadata] Protect= - "
                 + "commander-auto-curate will skip this cut. "
                 + "Remove the Protect= entry from the .dck to unlock.",
          },
          "protected",
        ));
      }
      if (r.name_known === false) {
        nameDiv.appendChild(el(
          "span",
          {
            class: "pill bad",
            style: "margin-left: 6px; font-size: 11px;",
            title: "Not found in Scryfall - likely a hallucinated card name",
          },
          "! not in Scryfall",
        ));
      }
      // Cutting a salty card is good news — surface the score
      // as a "good" pill so the user sees the audit reduced
      // table-talk-problematic picks.
      if (typeof r.salt === "number" && r.salt >= 2.0) {
        nameDiv.appendChild(el(
          "span",
          {
            class: "pill good",
            style: "margin-left: 6px; font-size: 11px;",
            title: `Cutting a salty card (EDHREC salt ${r.salt.toFixed(2)}/5.0). `
                 + `Lower-bracket playgroups will appreciate the reduction.`,
          },
          `cut salt ${r.salt.toFixed(1)}`,
        ));
      }
      wrap.appendChild(nameDiv);
      if (r.rationale) {
        wrap.appendChild(el("div", { class: "muted" }, r.rationale));
      }
      row.appendChild(wrap);
      row.appendChild(el("span", { class: "delta" }, ""));
      ul.appendChild(row);
    }
    container.appendChild(ul);
  }

  // EDHREC bracket-specific average-deck preview. Renders a
  // collapsible <details> grouped by EDHREC category (Creatures /
  // Lands / Ramp / ...) so users can compare their list to the
  // bracket archetype at a glance without leaving the audit panel.
  // Lazily — DOM only builds when the user opens the section.
  if (body.average_deck_preview && body.average_deck_preview.card_count > 0) {
    container.appendChild(renderAverageDeckPreview(body.average_deck_preview));
  }

  // Collapsible full-deck preview.
  const details = el("details", { style: "margin-top: 14px;" });
  details.appendChild(el(
    "summary", { class: "muted" }, "Show full proposed deck text",
  ));
  const pre = el("pre", {
    style: "background: var(--bg); border: 1px solid var(--border); "
         + "border-radius: 6px; padding: 10px; max-height: 320px; "
         + "overflow: auto; font-size: 12px;",
  });
  pre.textContent = body.proposed_text || "(empty)";
  details.appendChild(pre);
  container.appendChild(details);
}


// Two-version card-diff compare UI (#013). Two pickers over the deck's
// iteration history; "Compare" fetches /api/audit_diff and renders the
// added / removed / unchanged card delta between the chosen versions.
function renderVersionCompare(iterations) {
  const wrap = el("div", {
    class: "version-compare",
    style: "margin-top: 12px; border-top: 1px solid var(--border, #2a2a2a); padding-top: 10px;",
  });
  wrap.appendChild(el("p", {
    class: "muted",
    style: "margin: 0 0 6px; font-size: 12px;",
  }, "Compare two versions - card delta"));

  const label = (it) => {
    const ver = it.audit_version || `#${it.id}`;
    const verdict = it.verdict ? ` - ${it.verdict}` : "";
    const flag = it.milestone ? " *" : "";
    return `${ver}${flag} - ${it.deck_name || ("#" + it.id)}${verdict}`;
  };
  const mkSelect = (selectedIdx, name) => {
    const sel = el("select", {
      class: "version-compare-pick",
      "aria-label": name,
      style: "max-width: 46%; font-size: 12px; padding: 3px 4px;",
    });
    iterations.forEach((it, i) => {
      const opt = el("option", { value: String(it.id) }, label(it));
      if (i === selectedIdx) opt.setAttribute("selected", "selected");
      sel.appendChild(opt);
    });
    return sel;
  };

  // Default: oldest -> newest. iterations may arrive newest- or
  // oldest-first; either way the two extremes are the useful default.
  const fromSel = mkSelect(0, "Compare from version");
  const toSel = mkSelect(iterations.length - 1, "Compare to version");

  const controls = el("div", {
    style: "display: flex; gap: 6px; align-items: center; flex-wrap: wrap;",
  });
  controls.appendChild(fromSel);
  controls.appendChild(el("span", { class: "muted", style: "font-size: 12px;" }, "to"));
  controls.appendChild(toSel);
  const compareBtn = el("button", {
    class: "advise-btn",
    style: "font-size: 12px; padding: 4px 10px;",
  }, "Compare");
  controls.appendChild(compareBtn);
  wrap.appendChild(controls);

  const result = el("div", { style: "margin-top: 10px;" });
  wrap.appendChild(result);

  const cardList = (title, cards, cls) => {
    const box = el("div", { class: `diff-col diff-${cls}`, style: "flex: 1; min-width: 0;" });
    box.appendChild(el("h4", {
      style: "margin: 0 0 4px; font-size: 12px;",
    }, `${title} (${cards.length})`));
    if (!cards.length) {
      box.appendChild(el("p", { class: "muted", style: "font-size: 12px; margin: 0;" }, "-"));
      return box;
    }
    const ul = el("ul", { class: "diff-card-list", style: "margin: 0; padding-left: 16px; font-size: 12px;" });
    for (const c of cards) {
      const qty = c.qty && c.qty > 1 ? `${c.qty}x ` : "";
      ul.appendChild(el("li", {}, `${qty}${c.name}`));
    }
    box.appendChild(ul);
    return box;
  };

  compareBtn.addEventListener("click", async () => {
    const fromId = fromSel.value;
    const toId = toSel.value;
    result.innerHTML = "";
    if (fromId === toId) {
      result.appendChild(el("p", { class: "muted", style: "font-size: 12px;" },
        "Pick two different versions to compare."));
      return;
    }
    compareBtn.disabled = true;
    compareBtn.textContent = "Comparing...";
    try {
      const data = await fetchJSON(
        `/api/audit_diff?from_id=${encodeURIComponent(fromId)}&to_id=${encodeURIComponent(toId)}`,
      );
      const d = data.diff;
      result.appendChild(el("p", {
        class: "muted", style: "font-size: 12px; margin: 0 0 6px;",
      }, `${d.from_total} cards -> ${d.to_total} cards - ${d.unchanged} unchanged`));
      const cols = el("div", { style: "display: flex; gap: 16px;" });
      cols.appendChild(cardList("Added", d.added, "added"));
      cols.appendChild(cardList("Removed", d.removed, "removed"));
      result.appendChild(cols);
    } catch (e) {
      result.appendChild(el("p", { class: "muted", style: "font-size: 12px;" },
        `Compare failed: ${e.message}`));
    }
    compareBtn.disabled = false;
    compareBtn.textContent = "Compare";
  });

  return wrap;
}


// Rebuild #dashboard. Returns true when the audit panel of this deck
// was carried over from the previous render (so the caller must not
// start an automatic audit on top of it).
function renderDashboard(data, iterations) {
  const dash = $("dashboard");
  // Lift the audit panel out before the wipe (a soft refresh reaches
  // here with it still in the DOM); it is re-inserted below.
  _stashAuditPanel();
  const keptAuditPanel = _takeStashedAuditPanel(_activeDeckId);
  dash.innerHTML = "";
  _dashboardRenderSeq++;

  // What the Bracket tile shows; audits and sims of a deck with no
  // [Bn] filename tag run at this bracket (see _bracketOfActiveDeck).
  _activeDeckTileBracket =
    (data.stat_tiles && data.stat_tiles.bracket != null)
      ? data.stat_tiles.bracket : null;
  // Newest saved row of this deck: the parent of the next web save.
  for (const it of iterations) _noteSavedIteration(_activeDeckId, it.id);

  // Snapshot pricing for save_iteration. Captured here (not at fetch
  // time) so the value mirrors what the user is actually looking at —
  // soft-refresh re-renders this function with fresh data.
  _lastDashboardPriceUsd =
    (data.stat_tiles && typeof data.stat_tiles.est_price_usd === "number")
      ? data.stat_tiles.est_price_usd
      : null;
  _lastDashboardPricePartial =
    !!(data.stat_tiles && data.stat_tiles.price_partial);

  // Commander hero
  const hero = el("section", { class: "commander-hero" });
  hero.appendChild(el("div", { class: "name" }, data.commander.name || "Untitled"));
  if (data.commander.type_line) {
    hero.appendChild(el("div", { class: "type-line" }, data.commander.type_line));
  }
  const pips = el("div", { class: "color-pips" });
  for (const c of data.commander.color_identity || []) {
    pips.appendChild(el("span", { class: `color-pip cp-${c}` }, c));
  }
  hero.appendChild(pips);
  // Legality banner (always visible above action row).
  if (data.legality) {
    hero.appendChild(legalityBanner(data.legality, data));
  }

  // Action row — Propose / Run audit / Edit / Copy to Moxfield / Delete.
  const actions = el("div", { class: "hero-actions" });

  const proposeBtn = el("button", { class: "primary" }, "Propose changes");
  // Wrap so the PointerEvent isn't passed as ``opts`` -- the truthy
  // check ``(opts && opts.saveOnly)`` makes this work by accident
  // today (event has no saveOnly), but the binding's INTENT is
  // "open in A/B mode" so we make that explicit.
  proposeBtn.addEventListener("click", () => openProposeModal());
  actions.appendChild(proposeBtn);

  const auditBtn = el("button", {}, "Run audit");
  auditBtn.title = "Generate swap suggestions via heuristic + EDHREC";
  // Wrap in an arrow so the PointerEvent isn't passed as a positional
  // arg to loadAdvise (where it would be misread as sourceOverride
  // and serialize as "[object PointerEvent]" in the URL).
  auditBtn.addEventListener("click", () => loadAdvise(undefined, { scroll: true }));
  actions.appendChild(auditBtn);

  const editBtn = el("button", {}, "Edit deck");
  editBtn.addEventListener("click", () => openProposeModal({ saveOnly: true }));
  actions.appendChild(editBtn);

  const copyBtn = el("button", {}, "Copy to Moxfield");
  copyBtn.addEventListener("click", copyToMoxfield);
  actions.appendChild(copyBtn);

  const deleteBtn = el("button", { class: "danger" }, "Delete");
  deleteBtn.addEventListener("click", deleteDeck);
  actions.appendChild(deleteBtn);

  hero.appendChild(actions);
  dash.appendChild(hero);

  // Stat tiles
  const t = data.stat_tiles || {};
  const tiles = el("section", { class: "tile-grid" });
  tiles.appendChild(tile("Avg CMC", t.avg_cmc?.toFixed(2) ?? "-"));
  tiles.appendChild(tile("Lands", t.lands ?? "-"));
  // Bracket tile: heuristic recommendation + dropdown to override.
  // `bracket_name` carries the human label. The override re-fetches
  // /api/dashboard with the chosen bracket, so the user sees how
  // the heuristic shifts power-related fields. Second arg is the
  // explainable estimator payload (ManaFoundry parity) — estimated
  // vs declared with expandable reasons.
  tiles.appendChild(bracketTile(t, data.bracket_estimate));
  // A core payload omits the deferred keys entirely; the full
  // /api/dashboard payload always carries them (possibly as the empty
  // fallback shape). `undefined` is therefore the reliable "still
  // loading" signal — and `null`/empty stays "nothing to show".
  tiles.appendChild(priceTile(
    t, data.printing_savings, data.printing_savings === undefined,
  ));
  tiles.appendChild(tile(
    "Deck progress",
    `${data.deck_progress?.current ?? 0} / ${data.deck_progress?.target ?? 100}`,
  ));
  dash.appendChild(tiles);

  // Mana curve
  dash.appendChild(panel("Mana curve", curveBars(data.mana_curve || [], t.avg_cmc)));

  // Categories
  const catGrid = el("div", { class: "category-grid" });
  for (const [name, count] of Object.entries(data.categories || {})) {
    const cat = el("div", { class: "category" });
    cat.appendChild(el("span", {}, name.replace(/_/g, " ")));
    cat.appendChild(el("span", { class: "count" }, String(count)));
    catGrid.appendChild(cat);
  }
  // Salt-cards pill: surfaces EDHREC-ranked "high salt" picks the
  // deck is running. Complements the Game Changers count — GCs are
  // power signals; salt is table-talk signal. Click to inspect.
  const saltCount = data.legality?.salt_cards_count ?? 0;
  if (saltCount > 0) {
    const saltRow = el("div", { class: "salt-pill-row" });
    const pill = el("button", {
      class: "pill warn",
      style: "cursor: pointer; border: none;",
    }, `Salt cards: ${saltCount}`);
    // The payload lists only the highest-scoring salt cards while the
    // count covers all of them; say so rather than imply the list is
    // complete.
    const saltListed = data.legality.salt_cards || [];
    pill.title = saltListed
      .map((c) => `${c.name} (${c.score.toFixed(2)})`).join("\n")
      + (saltCount > saltListed.length
        ? `\n(top ${saltListed.length} of ${saltCount} shown)` : "");
    pill.addEventListener("click", () => showSaltCardsAlert(saltListed, saltCount));
    saltRow.appendChild(pill);
    catGrid.appendChild(saltRow);
  }
  // Forge sim-coverage pill: cards the vendored Forge build has no
  // script for. Forge silently plays on WITHOUT these cards ("An
  // unsupported card was requested" in the sim logs), so an A/B
  // verdict on such a deck rests on partial data — flag it before the
  // user trusts a sim. Hidden when the corpus is unavailable (fresh
  // checkout: `available` false means "couldn't check", NOT "all
  // clear") and when every card is supported.
  const cov = data.sim_coverage;
  if (cov && cov.available && cov.unsupported_count > 0) {
    const covRow = el("div", { class: "salt-pill-row" });
    const covPill = el("button", {
      class: "pill warn",
      style: "cursor: pointer; border: none;",
    }, `Forge can't simulate: ${cov.unsupported_count}`);
    covPill.title = (cov.unsupported_names || []).join("\n");
    covPill.addEventListener("click", () => showSimCoverageAlert(cov));
    covRow.appendChild(covPill);
    catGrid.appendChild(covRow);
  }
  dash.appendChild(panel("Categories", catGrid));

  // Theme tags
  if ((data.theme_tags || []).length) {
    const tags = el("div", { class: "tag-row" });
    for (const tg of data.theme_tags) tags.appendChild(el("span", { class: "tag" }, tg));
    dash.appendChild(panel("Theme tags", tags));
  }

  // Suggested adds — always render the panel with a "Get suggestions"
  // button so the user can request advise on demand.
  if (keptAuditPanel) {
    // The audit this deck already has (finished, failed or still
    // streaming) survives the rebuild untouched.
    dash.appendChild(keptAuditPanel);
  } else {
    const sugPanel = el("section", { class: "panel", id: "sug-panel" });
    sugPanel.appendChild(el("h3", {}, "Suggested adds"));
    if ((data.suggested_adds || []).length) {
      renderSuggestions(sugPanel, data.suggested_adds);
    } else {
      const btn = el("button", { class: "advise-btn" }, "Get suggestions");
      // Wrap so the PointerEvent isn't passed as sourceOverride -- same
      // bug shape as the "Run audit" button above.
      btn.addEventListener("click", () => loadAdvise(undefined, { scroll: true }));
      sugPanel.appendChild(btn);
      sugPanel.appendChild(el(
        "p", { class: "muted" },
        "Heuristic over EDHREC + recent match history. ",
        "Skips universal staples (Sol Ring etc).",
      ));
    }
    dash.appendChild(sugPanel);
  }

  // Lift picks (ManaFoundry parity — "Lift Web"). Cards that co-occur
  // with this deck's cards across the locally harvested corpus far
  // more often than chance predicts. Deferred on a core payload (the
  // corpus scan walks every .dck in the deck dir): the slot renders a
  // skeleton and loadDashboardSections fills, empties, or marks it
  // unavailable. On the full payload it renders inline as before —
  // absence / empty picks just skips the panel.
  const liftSlot = el("div", { id: "dash-section-lift_picks" });
  if (data.lift_picks === undefined) {
    renderSectionSkeleton(
      liftSlot, "Scanning deck corpus for lift picks...", "Lift picks",
    );
    dash.appendChild(liftSlot);
  } else {
    const liftPanel = liftPicksPanel(data.lift_picks);
    if (liftPanel) {
      liftSlot.appendChild(liftPanel);
      dash.appendChild(liftSlot);
    }
  }

  // Iteration history
  if (iterations.length) {
    const ul = el("ul", { class: "iteration-list" });
    for (const it of iterations) {
      const row = el("li", { class: "iteration" });
      row.appendChild(el("span", { class: `verdict ${it.verdict}` }, it.verdict));
      row.appendChild(el("span", { class: "name" }, it.deck_name));
      // `margin` is a raw game-count delta (wins_new - wins_old, see
      // _proposer_sim._ab_to_iteration_fields) — NOT percentage points,
      // so label it in games. "+2pp" here overstated a +2-game edge.
      const deltaText =
        it.margin != null
          ? `${it.margin > 0 ? "+" : ""}${it.margin} games`
          : it.win_rate_new != null
          ? `${Math.round(it.win_rate_new * 100)}%`
          : "";
      row.appendChild(el("span", { class: "delta" }, deltaText));
      ul.appendChild(row);
    }
    const histPanel = panel("Iteration history", ul);
    // "View graph" button — toggles a sibling <details> with the
    // SVG iteration chain. Only useful when ≥2 iterations exist
    // (one node alone is a dot, not a graph).
    if (iterations.length >= 2) {
      const graphWrap = el("div", { class: "iteration-graph-wrap" });
      const toggleBtn = el(
        "button",
        {
          class: "advise-btn",
          style: "margin-top: 8px; font-size: 12px; padding: 4px 10px;",
        },
        "View iteration graph",
      );
      let loaded = false;
      const graphContainer = el("div", {
        style: "margin-top: 10px;",
        hidden: "true",
      });
      toggleBtn.addEventListener("click", async () => {
        if (graphContainer.hidden && !loaded) {
          loaded = true;
          toggleBtn.disabled = true;
          toggleBtn.textContent = "Loading...";
          const graphDeckId = _activeDeckId;
          try {
            const data = await fetchJSON(
              `/api/iteration_graph?deck=${encodeURIComponent(graphDeckId)}`,
            );
            // Deck switched while the graph loaded: this panel is gone.
            if (_activeDeckId !== graphDeckId) return;
            graphContainer.appendChild(renderIterationGraph(data));
          } catch (e) {
            if (_activeDeckId !== graphDeckId) return;
            graphContainer.appendChild(el(
              "p", { class: "muted" },
              `Graph fetch failed: ${e.message}`,
            ));
          }
          toggleBtn.disabled = false;
        }
        graphContainer.hidden = !graphContainer.hidden;
        toggleBtn.textContent = graphContainer.hidden
          ? "View iteration graph"
          : "Hide iteration graph";
      });
      graphWrap.appendChild(toggleBtn);
      graphWrap.appendChild(graphContainer);
      histPanel.appendChild(graphWrap);

      // Two-version card diff (#013). Pick any two iterations and render
      // the added/removed/unchanged card delta side-by-side.
      histPanel.appendChild(renderVersionCompare(iterations));
    }
    dash.appendChild(histPanel);
  }

  // Per-audit-version verdict breakdown. Only show when the deck has
  // ≥5 iterations — below that, sample sizes are too small to draw
  // any per-version conclusion. Fires after the rest of the dashboard
  // renders so a slow knowledge_log query never blocks the first paint.
  if (iterations.length >= 5) {
    loadVerdictBreakdown(_activeDeckId, dash);
  }

  // Cost-evolution sparkline. Renders only when ≥2 iterations have
  // captured pricing snapshots (one point is a single dot, not a
  // line). Best-effort background fetch — never blocks the dashboard.
  if (iterations.length >= 2) {
    loadPricingSparkline(_activeDeckId, dash);
  }
  return !!keptAuditPanel;
}


// --- Progressive dashboard sections -----------------------------------
// `/api/dashboard/core` paints instantly; the slow attachments arrive
// here, one request per section, and swap themselves into the skeleton
// slot renderDashboard already laid out. Per the outage convention used
// throughout the app (see deck_health_ui's "…unavailable" tiles) a
// failed section renders an inline unavailable state in ITS OWN slot and
// nothing else on the page is affected.
//
// Slot ids are `dash-section-<name>`, where <name> is exactly the string
// the server advertises in `deferred_sections` — so adding a section
// server-side needs no client-side name table.

function _sectionSlot(name) {
  return document.getElementById("dash-section-" + name);
}

// `title` (optional) wraps the placeholder in a titled panel so a
// whole-panel section keeps its heading while loading; tile-level slots
// pass no title and get the bare line.
function renderSectionSkeleton(slot, label, title) {
  // aria-busy + a polite status line: sighted users get the shimmer,
  // screen-reader users get told this region is still loading.
  slot.setAttribute("aria-busy", "true");
  slot.innerHTML = "";
  const line = el("p", { class: "muted section-skeleton", role: "status" }, label);
  slot.appendChild(title ? panel(title, line) : line);
}

function renderSectionUnavailable(slot, label, title) {
  slot.setAttribute("aria-busy", "false");
  slot.innerHTML = "";
  const line = el("p", { class: "muted section-unavailable" }, label);
  slot.appendChild(title ? panel(title, line) : line);
}

// Fill one slot from a section response. Split out from the fetch loop
// so the render path is testable/readable on its own.
function applyDashboardSection(name, body) {
  const slot = _sectionSlot(name);
  if (!slot) return;
  slot.setAttribute("aria-busy", "false");
  const data = (body && body.data) || {};
  const failed = !body || body.status !== "ok";
  if (name === "pricing") {
    if (failed) {
      renderSectionUnavailable(slot, "Printing prices unavailable.");
      return;
    }
    slot.innerHTML = "";
    renderPricingSavings(slot, data.printing_savings);
    return;
  }
  if (name === "lift_picks") {
    if (failed) {
      renderSectionUnavailable(
        slot, "Lift picks unavailable (corpus scan failed).", "Lift picks",
      );
      return;
    }
    slot.innerHTML = "";
    const built = liftPicksPanel(data.lift_picks);
    // No picks is not an outage — it's an ordinary empty result (small
    // corpus). Drop the slot entirely, matching the pre-split behavior
    // where the panel simply never rendered.
    if (built) slot.appendChild(built);
    else slot.remove();
    return;
  }
  // Unknown section name (server advertised something this client
  // predates): leave whatever is in the slot rather than guessing.
}

async function loadDashboardSections(deckId, sections, bracket) {
  if (!deckId) return;
  const renderSeq = _dashboardRenderSeq;
  const names = (sections && sections.length)
    ? sections
    // Server didn't advertise (old build / full payload): nothing to do.
    : [];
  const qs = `deck=${encodeURIComponent(deckId)}`
    + (bracket != null ? `&bracket=${encodeURIComponent(bracket)}` : "");
  // Fired in parallel — the sections are independent, and a slow
  // pricing probe must not delay lift picks.
  await Promise.all(names.map(async (name) => {
    let body = null;
    try {
      body = await fetchJSON(`/api/dashboard/section/${encodeURIComponent(name)}?${qs}`);
    } catch (_e) {
      body = null;  // network/HTTP failure -> the unavailable state
    }
    // Stale-response guard, same contract as selectDeck: a section that
    // resolves after the user moved on (or after the dashboard was
    // rebuilt) must not paint into the newer dashboard.
    if (_isStaleDashboardLoad(renderSeq, deckId)) return;
    applyDashboardSection(name, body);
  }));
}


async function loadPricingSparkline(deckId, dashContainer) {
  if (!deckId) return;
  const renderSeq = _dashboardRenderSeq;
  try {
    const body = await fetchJSON(
      `/api/pricing_series?deck=${encodeURIComponent(deckId)}`,
    );
    // The dashboard this was started for may be gone (deck switch or
    // re-render): its panel must not land on the one now showing.
    if (_isStaleDashboardLoad(renderSeq, deckId)) return;
    const points = body.points || [];
    if (points.length < 2) return;  // can't draw a line from one point

    const W = 280;
    const H = 60;
    const PAD = 4;
    const prices = points.map((p) => p.total_price_usd);
    const minP = Math.min(...prices);
    const maxP = Math.max(...prices);
    const range = Math.max(1e-6, maxP - minP);

    // Map each point to (x, y) in the SVG viewBox.
    const coords = prices.map((p, i) => {
      const x = PAD + (i / (prices.length - 1)) * (W - PAD * 2);
      const y = H - PAD - ((p - minP) / range) * (H - PAD * 2);
      return [x, y];
    });
    const pathD = coords
      .map(([x, y], i) => `${i === 0 ? "M" : "L"} ${x.toFixed(1)} ${y.toFixed(1)}`)
      .join(" ");

    // Build the SVG. Using innerHTML for the path keeps the code
    // compact — `el()` doesn't have ergonomic SVG support.
    const svg = document.createElementNS(
      "http://www.w3.org/2000/svg", "svg",
    );
    svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
    svg.setAttribute("width", String(W));
    svg.setAttribute("height", String(H));
    svg.setAttribute("style", "display: block;");
    // Line
    const path = document.createElementNS(
      "http://www.w3.org/2000/svg", "path",
    );
    path.setAttribute("d", pathD);
    path.setAttribute("stroke", "var(--accent, #88c0ff)");
    path.setAttribute("stroke-width", "1.5");
    path.setAttribute("fill", "none");
    svg.appendChild(path);
    // Dots at each point with tooltip showing price + captured_at.
    for (let i = 0; i < coords.length; i++) {
      const [cx, cy] = coords[i];
      const c = document.createElementNS(
        "http://www.w3.org/2000/svg", "circle",
      );
      c.setAttribute("cx", cx.toFixed(1));
      c.setAttribute("cy", cy.toFixed(1));
      c.setAttribute("r", "2.5");
      c.setAttribute("fill", "var(--accent, #88c0ff)");
      const title = document.createElementNS(
        "http://www.w3.org/2000/svg", "title",
      );
      title.textContent =
        `$${prices[i].toFixed(2)}`
        + (points[i].captured_at
            ? ` @ ${String(points[i].captured_at).slice(0, 10)}`
            : "");
      c.appendChild(title);
      svg.appendChild(c);
    }

    const first = prices[0];
    const last = prices[prices.length - 1];
    const delta = last - first;
    const deltaPct = first > 0 ? (delta / first) * 100 : 0;
    const trend = delta >= 0 ? "up" : "down";
    const label = el(
      "p", { class: "muted", style: "font-size: 12px; margin: 4px 0;" },
      `Cost: $${first.toFixed(2)} -> $${last.toFixed(2)} `
      + `(${trend} $${Math.abs(delta).toFixed(2)}, `
      + `${deltaPct >= 0 ? "+" : ""}${deltaPct.toFixed(1)}% over `
      + `${points.length} iteration${points.length === 1 ? "" : "s"})`,
    );

    const container = el("div", {});
    container.appendChild(label);
    container.appendChild(svg);
    dashContainer.appendChild(panel("Cost over time", container));
  } catch (_e) {
    // Best-effort — never block the dashboard on the pricing query.
  }
}


async function loadVerdictBreakdown(deckId, dashContainer) {
  if (!deckId) return;
  const renderSeq = _dashboardRenderSeq;
  try {
    const body = await fetchJSON(
      `/api/verdict_breakdown?deck=${encodeURIComponent(deckId)}`,
    );
    if (_isStaleDashboardLoad(renderSeq, deckId)) return;
    const breakdown = body.breakdown || {};
    const versions = Object.keys(breakdown);
    if (versions.length === 0) return;
    const ul = el("ul", { class: "iteration-list" });
    // Sort by total descending so the most-sampled version reads first.
    versions.sort((a, b) =>
      (breakdown[b].total || 0) - (breakdown[a].total || 0));
    for (const v of versions) {
      const b = breakdown[v];
      const total = b.total || 0;
      const kept = b.kept || 0;
      const reverted = b.reverted || 0;
      const neutral = b.neutral || 0;
      const inconclusive = b.inconclusive || 0;
      const row = el("li", { class: "iteration" });
      row.appendChild(el("span", { class: "name" }, v));
      // Color the verdict count pills like the iteration list.
      const pills = el("div", { style: "display: flex; gap: 4px;" });
      if (kept) pills.appendChild(el(
        "span", { class: "verdict kept" }, `${kept} kept`,
      ));
      if (reverted) pills.appendChild(el(
        "span", { class: "verdict reverted" }, `${reverted} reverted`,
      ));
      if (neutral) pills.appendChild(el(
        "span", { class: "verdict neutral" }, `${neutral} neutral`,
      ));
      // Without this pill, low-N sims (verdict='inconclusive', counted
      // in `total` by knowledge_log.stats) silently deflate the
      // "kept/total" ratio below with no visible explanation.
      if (inconclusive) pills.appendChild(el(
        "span", { class: "verdict inconclusive" }, `${inconclusive} inconclusive`,
      ));
      row.appendChild(pills);
      const keptPct = total ? Math.round((kept / total) * 100) : 0;
      row.appendChild(el(
        "span", { class: "delta" },
        `${kept}/${total} kept (${keptPct}%)`,
      ));
      ul.appendChild(row);
      // Era split (2026-08-20). The counts above pool every measurement
      // era, and a 'kept' does not mean the same thing in each: era 1's
      // wins were credited to the wrong deck, era 3's kept/reverted came
      // from |margin| >= 4, era 4's require a significant binomial test,
      // era 5 scores finished games only, era 6 (2027-01-01) maps wins by
      // seat position and counts crashes and true draws as draws.
      // Show the per-era breakdown whenever a version's rows span more
      // than one era (or sit entirely in a pre-comparable one), so the
      // pooled ratio is never the only number on screen.
      const byEra = b.by_era || {};
      const eraKeys = Object.keys(byEra).sort();
      const comparable = String(body.comparable_era);
      if (eraKeys.length > 1 || (eraKeys.length === 1 && eraKeys[0] !== comparable)) {
        const parts = eraKeys.map((k) => {
          const e = byEra[k] || {};
          return `era ${k}: ${e.kept || 0}/${e.total || 0} kept`;
        });
        const note = el("li", { class: "muted", style: "font-size: 12px;" });
        note.textContent =
          `${parts.join("; ")} - only era ${comparable} verdicts are `
          + "comparable (significance-tested, finished games only, wins "
          + "mapped by seat position); earlier eras counted results "
          + "differently and do not pool with them.";
        ul.appendChild(note);
      }
    }
    const breakdownPanel = panel("Verdict by audit version", ul);
    // Mixed-data warnings from the server (stamps.notes): the counts
    // above pool rows from before and after the 2026-12-14 bracket
    // update, or from different Forge pilots. Paragraphs, not list
    // rows, so they never read as one more version.
    const stampNotes = (body.stamps && Array.isArray(body.stamps.notes))
      ? body.stamps.notes.filter((n) => typeof n === "string" && n.trim())
      : [];
    for (const n of stampNotes) {
      breakdownPanel.appendChild(el(
        "p",
        { class: "status-warn", style: "font-size: 12px; margin: 6px 0 0;",
          "data-stamp-note": "" },
        n,
      ));
    }
    dashContainer.appendChild(breakdownPanel);
  } catch (_e) {
    // Best-effort — never block the dashboard on the breakdown query.
  }
}

function renderSuggestions(container, suggestions) {
  // Clear children except the <h3>.
  while (container.children.length > 1) container.removeChild(container.lastChild);
  if (!suggestions.length) {
    container.appendChild(el("p", { class: "muted" }, "No suggestions found."));
    return;
  }
  const ul = el("ul", { class: "iteration-list" });
  for (const s of suggestions) {
    const row = el("li", { class: "iteration" });
    const pct = s.match_pct != null
      ? s.match_pct
      : Math.round((s.inclusion_pct || 0) + Math.min(s.synergy_pct || 0, 20));
    row.appendChild(el("span", { class: "verdict pending" }, `${pct}%`));
    const nameWrap = el("div");
    nameWrap.appendChild(el("div", { class: "name" }, s.card));
    if (s.rationale) {
      nameWrap.appendChild(el("div", { class: "muted" }, s.rationale));
    }
    row.appendChild(nameWrap);
    row.appendChild(el(
      "span", { class: "delta" },
      s.price_usd != null ? `$${Number(s.price_usd).toFixed(2)}` : "",
    ));
    ul.appendChild(row);
  }
  container.appendChild(ul);
}

function legalityBanner(legality, data) {
  const wrap = el("div", { class: "legality-banner" });
  // Legality pill.
  if (legality.all_legal) {
    wrap.appendChild(el("span", { class: "pill good" },
      "OK All cards legal in Commander"));
  } else if (legality.n_illegal > 0) {
    wrap.appendChild(el("span", { class: "pill bad" },
      `x ${legality.n_illegal} illegal card${legality.n_illegal === 1 ? "" : "s"}`));
  } else {
    // Nothing is known to be banned, but some cards have no legality
    // data in the local card cache. That is "not verified", not illegal:
    // showing "0 illegal cards" in red would read as a failure.
    const n = legality.n_unverified || 0;
    wrap.appendChild(el("span", { class: "pill warn" },
      n > 0
        ? `Legality not verified for ${n} card${n === 1 ? "" : "s"}`
        : "Legality not verified"));
  }
  // Deck-size pill — only show when the deck isn't 100 cards.
  // Universal staples-aware audit produces sub-100 proposed decks
  // when source is short; the warning prevents the user from
  // chasing 0-games Forge runs.
  if (legality.deck_size_ok === false) {
    const total = legality.deck_total ?? "?";
    const target = legality.deck_target ?? 100;
    // Branch the copy on the sign of the shortfall: an oversized deck
    // must not read "needs -2 more". NaN (unknown total) falls through
    // to the bare count.
    const diff = typeof total === "number" ? target - total : NaN;
    let sizeMsg;
    if (diff > 0) {
      sizeMsg = `Deck is ${total}/${target} - needs ${diff} more`;
    } else if (diff < 0) {
      sizeMsg = `Deck is ${total}/${target} - over by ${-diff}`;
    } else {
      sizeMsg = `Deck is ${total}/${target}`;
    }
    wrap.appendChild(el("span", { class: "pill bad" }, sizeMsg));
  }
  // Game Changers pill.
  const gcCount = legality.n_game_changers || 0;
  if (gcCount > 0) {
    const pill = el("span", { class: "pill warn" },
      `${gcCount} Game Changer${gcCount === 1 ? "" : "s"}`);
    pill.title = gameChangerPillTitle(legality);
    wrap.appendChild(pill);
  }
  // Declared-bracket breaches, by name (rules of 2026-12-14).
  for (const w of legality.bracket_warnings || []) {
    wrap.appendChild(el("span", { class: "pill bad" }, w));
  }
  // Source / Moxfield link.
  if (data.moxfield_url) {
    const link = el("a", {
      href: data.moxfield_url, target: "_blank",
      rel: "noopener noreferrer",
      class: "pill",
      style: "background: var(--panel-2); color: var(--accent); text-decoration: none;",
    }, "View on Moxfield");
    wrap.appendChild(link);

    // Verify-against-source button — diffs local vs live Moxfield.
    const verifyBtn = el("button", {
      class: "pill",
      style: "background: var(--panel-2); color: var(--text); border: 1px solid var(--border); cursor: pointer;",
    }, "Verify vs Moxfield");
    verifyBtn.addEventListener("click", verifyAgainstSource);
    wrap.appendChild(verifyBtn);
  } else {
    // No source attached — offer to attach one.
    const attachBtn = el("button", {
      class: "pill",
      style: "background: var(--panel-2); color: var(--muted); border: 1px solid var(--border); cursor: pointer;",
    }, "Attach Moxfield URL");
    attachBtn.addEventListener("click", attachMoxfieldUrl);
    wrap.appendChild(attachBtn);
  }
  return wrap;
}

async function attachMoxfieldUrl() {
  if (!_activeDeckId) return;
  const url = window.prompt(
    "Paste the Moxfield URL for this deck:\n" +
    "(e.g. https://moxfield.com/decks/abc123)",
    "",
  );
  if (!url) return;
  try {
    const resp = await fetch(
      `/api/deck_source?deck=${encodeURIComponent(_activeDeckId)}`,
      {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ moxfield_url: url }),
      },
    );
    const body = await resp.json();
    if (!resp.ok) {
      flashStatus(`Couldn't attach: ${body.error || resp.status}`);
      return;
    }
    flashStatus(`Linked to ${body.moxfield_url}`);
    // Soft-refresh so the banner reflects the new link without
    // blanking the rest of the dashboard. No sidebar-row lookup: the
    // raw id in a selector threw for a deck name with a quote in it.
    selectDeck(_activeDeckId, null, { soft: true });
  } catch (e) {
    flashStatus(`Network error: ${e.message}`);
  }
}

// The alert modal is ONE element shared by every alert (verify, Game
// Changers, illegal cards, salt, sim coverage, manual copy). Each opener
// takes a ticket; an async loader writes its answer only while its
// ticket is still the current one. Without it a slow "Verify vs
// Moxfield" answer landed in whatever alert was opened next, under that
// alert's title - or under another deck.
let _alertSeq = 0;

function _openAlert(title, loadingText) {
  const seq = ++_alertSeq;
  $("alert-title").textContent = title;
  const body = $("alert-body");
  body.className = "alert-body";
  body.innerHTML = "";
  if (loadingText) body.appendChild(el("p", { class: "muted" }, loadingText));
  return { seq, body, isCurrent: () => seq === _alertSeq };
}

async function verifyAgainstSource() {
  if (!_activeDeckId) return;
  const alert = _openAlert(
    "Verify vs Moxfield source", "Fetching live Moxfield deck and diffing...");
  const body = alert.body;
  showModal("alert-modal");
  try {
    const resp = await fetchJSON(
      `/api/verify_against_source?deck=${encodeURIComponent(_activeDeckId)}`,
    );
    if (!alert.isCurrent()) return;
    body.innerHTML = "";
    body.appendChild(el(
      "p", {},
      el("a", {
        href: resp.source_url, target: "_blank",
        rel: "noopener noreferrer",
        style: "color: var(--accent);",
      }, resp.source_url),
    ));
    // commander_changed is an additive server field (older responses
    // simply lack it, which coerces to false — same as before the fix).
    // It must gate the "In sync" pill: the [Main] diff can be empty
    // while the deck was re-helmed on Moxfield, and a commander swap
    // is the one drift that invalidates everything downstream.
    const cmdrChanged = !!resp.commander_changed;
    if (resp.in_local_only.length === 0 && resp.in_remote_only.length === 0
        && !cmdrChanged) {
      body.appendChild(el(
        "p", {}, el("span", { class: "pill good" },
          `In sync - ${resp.matched} cards match`),
      ));
      return;
    }
    body.appendChild(el(
      "p", {},
      el("span", { class: "pill warn" },
        `Drift detected - ${resp.matched} matched, ` +
        `${resp.in_local_only.length} only-local, ` +
        `${resp.in_remote_only.length} only-remote` +
        (cmdrChanged ? ", commander changed" : "")),
    ));
    if (cmdrChanged) {
      body.appendChild(el("h4", {}, "Commander changed"));
      const ul = el("ul");
      ul.appendChild(el(
        "li", {},
        `Local: ${(resp.local_commanders || []).join(" / ") || "(none)"}`,
      ));
      ul.appendChild(el(
        "li", {},
        `Moxfield: ${(resp.remote_commanders || []).join(" / ") || "(none)"}`,
      ));
      body.appendChild(ul);
    }
    if (resp.in_local_only.length) {
      body.appendChild(el("h4", {}, "In your local copy but not on Moxfield"));
      const ul = el("ul");
      for (const c of resp.in_local_only) ul.appendChild(el("li", {}, c));
      body.appendChild(ul);
    }
    if (resp.in_remote_only.length) {
      body.appendChild(el("h4", {}, "On Moxfield but not in your local copy"));
      const ul = el("ul");
      for (const c of resp.in_remote_only) ul.appendChild(el("li", {}, c));
      body.appendChild(ul);
    }
  } catch (e) {
    if (!alert.isCurrent()) return;
    setMessage(body, "muted", `Verify failed: ${e.message}`);
  }
}

function bracketTile(t, estimate) {
  const t_node = el("div", { class: "tile" });
  t_node.appendChild(el("div", { class: "label" }, "Bracket"));
  const num = t.bracket ?? t.power_level ?? "-";
  const label = t.bracket_name ? ` (${t.bracket_name})` : "";
  t_node.appendChild(el("div", { class: "value" }, `${num}${label}`));
  if (t.n_game_changers != null) {
    t_node.appendChild(el(
      "div", { class: "sub" },
      `${t.n_game_changers} game changer${t.n_game_changers === 1 ? "" : "s"}`,
    ));
  }
  // Explainable bracket estimate (ManaFoundry parity). Backend rule:
  // |estimate - declared| >= 2 is a hard "mismatch" (warn styling),
  // == 1 is a soft "check" — mismatch_level carries which. A
  // "low_signal" level means the estimate is low-confidence (signal
  // starvation): render neutral "unavailable/low-signal" copy, never
  // the warn styling — the estimator has no evidence against the
  // declared tag. Reasons render inside a collapsed <details>,
  // matching the lazy-expand pattern used by priceTile's savings
  // breakdown.
  if (estimate && estimate.estimate != null) {
    const declared = estimate.declared;
    // null | "check" | "mismatch" | "low_signal"
    const level = estimate.mismatch_level;
    let text;
    if (declared == null) {
      text = `Estimated bracket: ${estimate.estimate}`;
    } else if (level === "low_signal") {
      text = `Estimated bracket: unavailable/low-signal: ${estimate.estimate}? - insufficient signal (declared ${declared})`;
    } else if (level === "mismatch") {
      text = `Estimated bracket: ${estimate.estimate} - declared ${declared} ! mismatch`;
    } else if (level === "check") {
      text = `Estimated bracket: ${estimate.estimate} - declared ${declared} (check)`;
    } else {
      text = `Estimated bracket: ${estimate.estimate} - declared ${declared} OK`;
    }
    const style = level === "mismatch"
      ? "color: var(--warn, #d4a017); font-weight: 600;"
      : level === "check"
      ? "color: var(--warn, #d4a017);"
      : "";
    t_node.appendChild(el("div", { class: "sub", style }, text));
    if ((estimate.reasons || []).length) {
      const details = el("details", { style: "margin-top: 6px;" });
      details.appendChild(el(
        "summary",
        { class: "muted", style: "cursor: pointer; font-size: 12px;" },
        `Why B${estimate.estimate}? (${estimate.confidence} confidence)`,
      ));
      const ul = el("ul", {
        style: "margin: 6px 0 0; padding-left: 16px; font-size: 12px; "
             + "text-align: left; max-height: 180px; overflow: auto;",
      });
      for (const r of estimate.reasons) {
        ul.appendChild(el("li", { style: "margin-bottom: 3px;" }, r));
      }
      details.appendChild(ul);
      t_node.appendChild(details);
    }
  }
  // Bracket auto-inference divergence warning. When the heuristic
  // disagrees with the user's declared bracket, surface that so they
  // can update the filename or accept the mismatch knowingly. Only
  // warn when inferred is HIGHER (deck is more powerful than declared)
  // — under-declaring power level is the foot-gun; over-declaring is
  // not.
  if (
    t.inferred_bracket != null
    && t.bracket != null
    && t.inferred_bracket > t.bracket
  ) {
    t_node.appendChild(el(
      "div",
      { class: "sub", style: "color: var(--warn, #d4a017);" },
      `Heuristic suggests B${t.inferred_bracket} (this deck looks `
      + `more powerful than declared)`,
    ));
  }
  // Override dropdown — change rebuilds dashboard with the new bracket.
  const ctrl = el("div", { class: "bracket-control" });
  ctrl.appendChild(el("span", { class: "muted", "aria-hidden": "true" }, "Override:"));
  const sel = el("select", { "aria-label": "Override bracket" });
  for (const [v, name] of [
    // Names as of WotC's Commander Brackets update of 2026-12-14
    // (2 was Core, 3 Upgraded, 4 Optimized, 5 cEDH). Mirrors
    // bracket_rules.BRACKET_NAMES; pinned by tests/test_bracket_rules.py.
    [1, "1 Exhibition"], [2, "2 Battlecruiser"], [3, "3 Clash"],
    [4, "4 High-Power"], [5, "5 Unlimited"],
  ]) {
    const opt = el("option", { value: String(v) }, name);
    if (Number(v) === Number(num)) opt.setAttribute("selected", "selected");
    sel.appendChild(opt);
  }
  sel.addEventListener("change", async (ev) => {
    const newBracket = ev.target.value;
    if (!_activeDeckId) return;
    // Pin the deck this reload was kicked off for so a deck switch
    // mid-fetch doesn't let the stale response (or its error toast)
    // overwrite the newly selected deck's dashboard — same guard as
    // selectDeck.
    const deckId = _activeDeckId;
    // The explicit pick now wins for this deck's audits, sims and
    // dashboard (see _bracketOfActiveDeck), tag or no tag.
    _bracketOverrides.set(deckId, Number(newBracket));
    const dash = $("dashboard");
    // Same rule as selectDeck: the audit panel of this deck survives
    // the rebuild (a running audit used to finish into a detached node).
    _stashAuditPanel();
    setMessage(dash, "empty-state", `Reloading with bracket ${newBracket}...`);
    try {
      const [data, iters] = await Promise.all([
        fetchJSON(
          `/api/dashboard/core?deck=${encodeURIComponent(deckId)}`
          + `&bracket=${newBracket}`,
        ),
        fetchJSON(`/api/iterations?deck=${encodeURIComponent(deckId)}`),
      ]);
      if (_activeDeckId !== deckId) return;
      renderDashboard(data, iters.iterations || []);
      // Same progressive fill as the initial load — a bracket change
      // must not reintroduce the long blocking wait.
      loadDashboardSections(deckId, data.deferred_sections, newBracket);
    } catch (e) {
      if (_activeDeckId !== deckId) return;
      _stashedAuditPanel = null;
      setMessage(dash, "empty-state", `Error: ${e.message}`);
    }
  });
  ctrl.appendChild(sel);
  t_node.appendChild(ctrl);
  return t_node;
}

async function copyToMoxfield() {
  if (!_activeDeckId) return;
  let text;
  let leftOutNote = "";
  try {
    const body = await fetchJSON(
      `/api/moxfield_format?deck=${encodeURIComponent(_activeDeckId)}`,
    );
    text = body.text || "";
    // Sideboard / considering lines the server left out of the text
    // (2027-01-01): said on the page so the shorter list is no surprise.
    leftOutNote = typeof body.left_out_note === "string" ? body.left_out_note : "";
  } catch (e) {
    flashStatus(`Couldn't fetch deck text: ${e.message}`);
    return;
  }

  if (!text) {
    flashStatus("Deck has no card lines to copy.");
    return;
  }

  // Try the modern Clipboard API. In some browsers it rejects when
  // the document isn't focused or the page isn't a secure context.
  // Fall back to a hidden textarea + execCommand('copy') which works
  // on http://127.0.0.1 even when the Clipboard API doesn't.
  const ok = await tryClipboardWrite(text);
  if (ok) {
    flashStatus(
      "Copied to clipboard - paste into Moxfield's bulk-edit."
      + (leftOutNote ? ` ${leftOutNote}` : ""),
    );
    return;
  }

  // Last resort: open a fallback dialog with the text selected so the
  // user can Ctrl+C manually.
  showFallbackCopyDialog(text, leftOutNote);
}

async function tryClipboardWrite(text) {
  // Path 1: navigator.clipboard.writeText (requires secure context +
  // window focus).
  if (navigator.clipboard && navigator.clipboard.writeText) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch (_) {
      // Fall through to legacy path.
    }
  }
  // Path 2: legacy execCommand. Build a temp textarea, select, copy.
  try {
    const ta = document.createElement("textarea");
    ta.value = text;
    // Off-screen but selectable.
    ta.style.position = "fixed";
    ta.style.top = "-1000px";
    ta.style.left = "-1000px";
    ta.style.opacity = "0";
    ta.setAttribute("readonly", "");
    document.body.appendChild(ta);
    ta.focus();
    ta.select();
    ta.setSelectionRange(0, ta.value.length);
    const ok = document.execCommand && document.execCommand("copy");
    document.body.removeChild(ta);
    return !!ok;
  } catch (_) {
    return false;
  }
}

function showFallbackCopyDialog(text, leftOutNote) {
  // Reuse the alert modal as a generic "select-this-text" dialog.
  const body = _openAlert("Copy this text manually").body;
  body.appendChild(el(
    "p", { class: "muted" },
    "Browser blocked the clipboard write. Select the box below " +
    "(Ctrl+A) and copy with Ctrl+C, then paste into Moxfield's " +
    "bulk-edit page.",
  ));
  if (leftOutNote) {
    body.appendChild(el("p", { class: "muted", id: "moxfield-left-out" }, leftOutNote));
  }
  const ta = el("textarea", {
    spellcheck: "false",
    style: "width: 100%; min-height: 240px; font-family: ui-monospace, "
         + "SFMono-Regular, Consolas, monospace; font-size: 12px; "
         + "background: var(--bg); color: var(--text); border: "
         + "1px solid var(--border); border-radius: 6px; padding: 10px;",
  });
  ta.value = text;
  body.appendChild(ta);
  showModal("alert-modal");
  // Pre-select the textarea content so a single Ctrl+C copies it.
  setTimeout(() => { ta.focus(); ta.select(); }, 50);
}

async function deleteDeck() {
  if (!_activeDeckId) return;
  if (!confirm(`Delete "${_activeDeckId}"? This removes the .dck file from disk.`)) {
    return;
  }
  try {
    const resp = await fetch(
      `/api/deck_text?deck=${encodeURIComponent(_activeDeckId)}`,
      {
        // No body, but the server's cross-origin mutation gate requires
        // Content-Type: application/json on EVERY mutating method (it
        // forces a CORS preflight so foreign pages can't drive this
        // localhost API); a bare DELETE would now 415.
        method: "DELETE",
        headers: { "Content-Type": "application/json" },
      },
    );
    if (!resp.ok) {
      flashStatus(`Delete failed: ${resp.status}`);
      return;
    }
    flashStatus("Deck deleted.");
    _activeDeckId = null;
    $("dashboard").innerHTML = '<p class="empty-state">Select a deck on the left to load its dashboard.</p>';
    loadDecks();
  } catch (e) {
    flashStatus(`Delete failed: ${e.message}`);
  }
}

function flashStatus(msg) {
  // Reuse the health badge as a transient toast - simple + visible.
  // ONE timer and ONE saved base text (_healthBaseText): a second toast
  // inside the window used to capture the first toast as "the original"
  // and leave it on screen until the next health refresh.
  const badge = $("health-badge");
  if (!badge) return;
  if (_toastTimer) clearTimeout(_toastTimer);
  badge.textContent = msg;
  badge.title = "";
  // Announce it: the badge itself is not a live region (its 60s health
  // refresh would be read out every minute), so the message is mirrored
  // into a visually hidden role=status node.
  const live = $("toast-live");
  if (live) live.textContent = msg;
  _toastTimer = setTimeout(() => {
    _toastTimer = null;
    badge.textContent = _healthBaseText;
    badge.title = _healthBaseTitle;
    if (live) live.textContent = "";
  }, _TOAST_MS);
}

// Game Changers + Illegal Cards alert modals.
async function showGameChangersAlert() {
  const alert = _openAlert("Game Changers", "Loading...");
  const body = alert.body;
  const alertDeckId = _activeDeckId;
  showModal("alert-modal");
  try {
    const list = await fetchJSON("/api/game_changers");
    if (!alert.isCurrent()) return;
    body.innerHTML = "";
    // Rule summary + categories render in bracket_rules_ui.js (rules of
    // 2026-12-14; the old copy here said Bracket 3 expects zero).
    body.appendChild(el("p", { class: "muted" }, gameChangersBlurb(list.count)));
    if (alertDeckId) {
      try {
        const audit = await fetchJSON(
          `/api/deck_audit?deck=${encodeURIComponent(alertDeckId)}`
          + _bracketOverrideQuery(alertDeckId),
        );
        if (!alert.isCurrent()) return;
        if (audit.in_deck_game_changers.length) {
          body.appendChild(el(
            "p", {},
            el("span", { class: "pill warn" },
               `${audit.in_deck_game_changers.length} in this deck`),
          ));
          const ul = el("ul");
          for (const c of audit.in_deck_game_changers) {
            ul.appendChild(gameChangerItem(c, audit.game_changer_categories));
          }
          body.appendChild(ul);
          const breaches = renderBracketWarnings(audit.bracket_warnings);
          if (breaches) body.appendChild(breaches);
        } else {
          body.appendChild(el(
            "p", {}, el("span", { class: "pill good" },
                        "None in this deck"),
          ));
        }
      } catch (e) {
        if (!alert.isCurrent()) return;
        // Say so: a missing section used to read as "none in this deck".
        body.appendChild(el(
          "p", { class: "muted" },
          `Could not check this deck for Game Changers: ${e.message}`,
        ));
      }
    }
    body.appendChild(el(
      "details", {},
      el("summary", { class: "muted" }, "Show full Game Changers list"),
      renderGameChangersByCategory(list.cards, list.categories),
    ));
  } catch (e) {
    if (!alert.isCurrent()) return;
    setMessage(body, "muted", `Could not load Game Changers: ${e.message}`);
  }
}

async function showIllegalAlert() {
  const alert = _openAlert("Illegal cards", "Loading...");
  const body = alert.body;
  showModal("alert-modal");
  if (!_activeDeckId) {
    body.innerHTML = '<p class="muted">Select a deck first to check for illegal cards.</p>';
    return;
  }
  try {
    const audit = await fetchJSON(
      `/api/deck_audit?deck=${encodeURIComponent(_activeDeckId)}`
      + _bracketOverrideQuery(_activeDeckId),
    );
    if (!alert.isCurrent()) return;
    body.innerHTML = "";
    const illegal = audit.illegal_cards || [];
    // Cards whose ban status the server could not read (not cached yet,
    // or Scryfall unavailable). "No banned cards found" among the rest
    // is not "all legal", so the green state needs both lists empty.
    const unverified = audit.unverified_cards || [];
    if (illegal.length) {
      body.appendChild(el(
        "p", {}, el("span", { class: "pill bad" },
                    `${illegal.length} banned in Commander`),
      ));
      const ul = el("ul");
      for (const c of illegal) ul.appendChild(el("li", {}, c));
      body.appendChild(ul);
    } else if (unverified.length) {
      body.appendChild(el(
        "p", {}, el("span", { class: "pill warn" },
                    `Could not verify ${unverified.length} `
                    + `card${unverified.length === 1 ? "" : "s"}`),
      ));
      body.appendChild(el(
        "p", { class: "muted" },
        "No banned cards were found among the cards that could be checked. "
        + "The ban status of the cards below is unknown.",
      ));
    } else {
      body.appendChild(el(
        "p", {}, el("span", { class: "pill good" },
                    "All cards are legal in Commander."),
      ));
    }
    if (unverified.length) {
      body.appendChild(el("h4", {}, "Not verified"));
      const ul = el("ul");
      for (const c of unverified) ul.appendChild(el("li", {}, c));
      body.appendChild(ul);
    }
    if (audit.warnings.length) {
      body.appendChild(el("h4", {}, "Other warnings"));
      const ul = el("ul");
      for (const w of audit.warnings) ul.appendChild(el("li", {}, w));
      body.appendChild(ul);
    }
  } catch (e) {
    if (!alert.isCurrent()) return;
    setMessage(body, "muted", `Audit failed: ${e.message}`);
  }
}

// `totalCount` is legality.salt_cards_count: every salt-list card in the
// deck. `saltCards` may be only the highest-scoring few of them.
function showSaltCardsAlert(saltCards, totalCount) {
  const body = _openAlert("Salt cards").body;
  body.appendChild(el(
    "p", { class: "muted" },
    "EDHREC ranks these as the most-disliked cards across Commander " +
    "tables. Higher scores = more table-talk friction. B1-B3 decks " +
    "should keep these to a minimum.",
  ));
  if (!saltCards || !saltCards.length) {
    body.appendChild(el(
      "p", {}, el("span", { class: "pill good" }, "None in this deck"),
    ));
  } else {
    const total = Math.max(Number(totalCount) || 0, saltCards.length);
    body.appendChild(el(
      "p", {}, el("span", { class: "pill warn" }, `${total} in this deck`),
    ));
    if (total > saltCards.length) {
      body.appendChild(el(
        "p", { class: "muted", "data-salt-note": "truncated" },
        `Showing the ${saltCards.length} highest-scoring of ${total}; `
        + `${total - saltCards.length} more are not listed here.`,
      ));
    }
    const ul = el("ul");
    for (const c of saltCards) {
      ul.appendChild(el(
        "li", {},
        `${c.name} `,
        el("span", { class: "muted" }, `(score ${c.score.toFixed(2)})`),
      ));
    }
    body.appendChild(ul);
  }
  showModal("alert-modal");
}

// Sim-coverage detail modal. `cov` is the dashboard payload's
// `sim_coverage` object ({available, checked_count, unsupported_count,
// unsupported_names}) — see routes_dashboard._sim_coverage. Only ever
// invoked from the pill, which renders solely when the corpus was
// available AND at least one card is unsupported; the empty branch is
// defensive.
function showSimCoverageAlert(cov) {
  const body = _openAlert("Forge sim coverage").body;
  body.appendChild(el(
    "p", { class: "muted" },
    "The vendored Forge build has no card script for these cards. " +
    "Simulations run WITHOUT them (Forge logs 'An unsupported card " +
    "was requested' and plays on), so sim win rates for this deck " +
    "are built on partial data.",
  ));
  const names = (cov && cov.unsupported_names) || [];
  if (!names.length) {
    body.appendChild(el(
      "p", {}, el("span", { class: "pill good" }, "All cards supported"),
    ));
  } else {
    body.appendChild(el(
      "p", {}, el("span", { class: "pill warn" },
                  `${names.length} of ${cov.checked_count} cards unsupported`),
    ));
    const ul = el("ul");
    for (const name of names) ul.appendChild(el("li", {}, name));
    body.appendChild(ul);
  }
  showModal("alert-modal");
}

function openNewDeckModal() {
  $("new-deck-status").textContent = "";
  $("new-mox-name").value = "";
  $("new-mox-url").value = "";
  $("new-paste-name").value = "";
  $("new-paste-text").value = "";
  const bulkUrls = $("new-bulk-urls");
  if (bulkUrls) bulkUrls.value = "";
  const bulkResult = $("new-bulk-result");
  if (bulkResult) bulkResult.innerHTML = "";
  // FP-014.4 build tab — clear the last run's inputs + summary.
  const bCmdr = $("new-build-commander");
  if (bCmdr) bCmdr.value = "";
  const bPartner = $("new-build-partner");
  if (bPartner) bPartner.value = "";
  const bName = $("new-build-name");
  if (bName) bName.value = "";
  const bSummary = $("new-build-summary");
  if (bSummary) bSummary.innerHTML = "";
  // Preselect the "Default bracket" saved in Settings (it used to be
  // stored and never read; the pickers always opened on 3).
  const defaultBracket = Number(_serverConfig.default_bracket);
  if (Number.isInteger(defaultBracket) && defaultBracket >= 1 && defaultBracket <= 5) {
    for (const id of ["new-mox-bracket", "new-paste-bracket", "new-build-bracket"]) {
      const sel = $(id);
      if (sel) sel.value = String(defaultBracket);
    }
  }
  // The "prefer owned" toggle is only meaningful with a registered
  // collection; grey it out (with a note) otherwise so the user isn't
  // misled into thinking an inert option does something.
  refreshBuildOwnedToggle();
  showModal("new-deck-modal");
}

// Enable/disable the build "prefer owned" toggle based on whether a
// collection is registered. Owned-bias (and its buy-list) do nothing
// without one, so we disable + annotate rather than silently no-op.
async function refreshBuildOwnedToggle() {
  const cb = $("new-build-owned");
  const note = $("new-build-owned-note");
  if (!cb) return;
  try {
    const st = await fetchJSON("/api/collection");
    if (st.configured) {
      cb.disabled = false;
      if (note) note.textContent = `(${st.count} cards registered)`;
    } else {
      cb.disabled = true;
      cb.checked = false;
      if (note) note.textContent = "(no collection registered - Settings)";
    }
  } catch (e) {
    // Non-fatal: leave the toggle usable; the backend no-ops owned-bias
    // anyway when no collection exists.
    if (note) note.textContent = "";
  }
}

function switchTab(name) {
  document.querySelectorAll(".tab").forEach((t) => {
    const isActive = t.dataset.tab === name;
    t.classList.toggle("active", isActive);
    // Keep the ARIA tab state in sync with the visual underline
    // (index.html ships role=tab + aria-selected on these buttons).
    t.setAttribute("aria-selected", isActive ? "true" : "false");
  });
  document.querySelectorAll(".tab-panel").forEach((p) => {
    p.hidden = p.id !== `tab-${name}`;
  });
}

async function importMoxfield() {
  const name = $("new-mox-name").value.trim();
  const url = $("new-mox-url").value.trim();
  const bracket = parseInt($("new-mox-bracket").value, 10);
  const status = $("new-deck-status");
  if (!url) {
    status.textContent = "Enter a Moxfield or Archidekt deck URL (or a Moxfield id).";
    return;
  }
  status.textContent = /archidekt\.com/i.test(url) ? "Fetching from Archidekt..." : "Fetching from Moxfield...";
  try {
    const resp = await fetch("/api/import_deck", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name, moxfield_url: url, bracket }),
    });
    const body = await resp.json();
    if (!resp.ok) {
      status.textContent = `Error: ${body.error || resp.status}${body.detail ? " - " + body.detail : ""}`;
      return;
    }
    status.textContent = `Imported as ${body.filename}.`;
    hideModal("new-deck-modal");
    await loadDecks();
  } catch (e) {
    status.textContent = `Network error: ${e.message}`;
  }
}

async function bulkImportFromTextarea() {
  const textarea = $("new-bulk-urls");
  const result = $("new-bulk-result");
  const status = $("new-deck-status");
  const raw = (textarea.value || "").split(/\r?\n/);
  const urls = raw.map((s) => s.trim()).filter((s) => s.length > 0);

  result.innerHTML = "";
  if (urls.length === 0) {
    status.textContent = "Paste at least one Moxfield URL.";
    return;
  }
  if (urls.length > 50) {
    status.textContent =
      `Too many URLs (${urls.length}). Max 50 per batch - split it up.`;
    return;
  }

  status.textContent =
    `Importing ${countNoun(urls.length, "deck")}...`;
  // Disable the button while the batch runs so the user doesn't fire
  // a second concurrent batch by accident — the backend would dedupe
  // but the UX gets confused.
  const btn = $("new-bulk-import");
  btn.disabled = true;
  try {
    const body = await postBulkImport(urls, false);
    if (!body) return;
    renderBulkResult(result, body);
    if (body.success_count > 0) {
      // Refresh the deck list so newly-imported decks appear without a
      // page reload. The modal stays open so the user can review the
      // per-URL outcomes.
      await loadDecks();
    }
  } catch (e) {
    status.textContent = `Network error: ${e.message}`;
  } finally {
    btn.disabled = false;
  }
}

// POST one bulk-import batch and write the headline. `refresh` asks the
// server to re-import decks it already has (it keeps a backup of each
// file it replaces). Returns the body, or null after an error answer.
async function postBulkImport(urls, refresh) {
  const status = $("new-deck-status");
  const resp = await fetch("/api/bulk_import", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(
      refresh ? { urls, is_user: true, refresh: true } : { urls, is_user: true }),
  });
  const body = await resp.json();
  if (!resp.ok) {
    status.textContent = `Error: ${body.error || resp.status}`
      + (body.detail ? ` - ${body.detail}` : "");
    return null;
  }
  const refreshed = (body.successes || []).filter((s) => s && s.refreshed).length;
  status.textContent =
    `Done: ${body.success_count} imported`
    + (refreshed ? ` (${refreshed} re-imported over an existing deck)` : "")
    + `, ${countNoun(body.duplicate_count, "duplicate")}, `
    + `${body.failure_count} failed.`;
  return body;
}

function renderBulkResult(container, body) {
  container.innerHTML = "";
  const summary = el(
    "p",
    { class: "muted", style: "margin-top: 8px;" },
    `${body.success_count}/${body.total} succeeded`,
  );
  container.appendChild(summary);

  function listBlock(label, entries, cls) {
    if (!entries.length) return;
    container.appendChild(el(
      "h5",
      { style: "margin: 8px 0 4px 0; font-size: 13px;" },
      `${label} (${entries.length})`,
    ));
    const ul = el("ul", {
      style: "list-style: none; padding: 0; margin: 0; font-size: 12px;",
    });
    for (const e of entries) {
      const li = el("li", { class: cls, style: "padding: 1px 0;" });
      if (e.path) {
        // Success row: deck filename
        const fname = e.path.split(/[\\/]/).pop();
        li.appendChild(el("span", {}, `OK ${fname}`));
        if (e.refreshed) {
          // Re-imported over a deck that was already here; the server
          // kept the previous file.
          li.appendChild(el(
            "span", { class: "muted", style: "margin-left: 6px;" },
            "re-imported; previous file kept as "
            + (e.backup_path
              ? String(e.backup_path).split(/[\\/]/).pop()
              : "a backup"),
          ));
        }
      } else if (e.existing_path || e.reason) {
        // Duplicate row: what was asked for, why it was skipped, and
        // the deck file that is already here.
        li.appendChild(el(
          "span",
          { class: "muted" },
          `skipped: ${e.deck_id || e.url} (${e.reason || "duplicate"})`
          + (e.existing_path
            ? ` - already imported as ${String(e.existing_path).split(/[\\/]/).pop()}`
            : ""),
        ));
      } else if (e.error) {
        // Failure row: URL + error
        li.appendChild(el(
          "span",
          { class: "pill bad", style: "display: inline-block;" },
          `x ${e.url}`,
        ));
        li.appendChild(el(
          "div",
          { class: "muted", style: "margin-left: 14px;" },
          e.error,
        ));
      }
      ul.appendChild(li);
    }
    container.appendChild(ul);
  }

  listBlock("Imported", body.successes || [], "");
  listBlock("Duplicates", body.duplicates || [], "muted");
  // Offer to re-import the decks that were skipped as already here.
  const dupUrls = (body.duplicates || [])
    .map((d) => d && d.url).filter(Boolean);
  if (dupUrls.length) {
    const again = el("button", { class: "btn-sm", type: "button" },
      `Re-import ${countNoun(dupUrls.length, "duplicate")}`);
    again.title = "Fetch these decks again and replace the local copies. "
      + "The server keeps a backup of each file it replaces.";
    again.addEventListener("click", async () => {
      if (!window.confirm(
        `Re-import ${countNoun(dupUrls.length, "deck")} and replace the `
        + "local copies? A backup of each replaced file is kept.",
      )) return;
      again.disabled = true;
      try {
        const redo = await postBulkImport(dupUrls, true);
        if (!redo) { again.disabled = false; return; }
        renderBulkResult(container, redo);
        if (redo.success_count > 0) await loadDecks();
      } catch (err) {
        $("new-deck-status").textContent = `Network error: ${err.message}`;
        again.disabled = false;
      }
    });
    container.appendChild(again);
  }
  listBlock("Failed", body.failures || [], "");
}

async function createPasteDeck() {
  const name = $("new-paste-name").value.trim();
  const text = $("new-paste-text").value;
  const bracket = parseInt($("new-paste-bracket").value, 10);
  const status = $("new-deck-status");
  if (!name) {
    status.textContent = "Display name is required.";
    return;
  }
  if (!text.trim()) {
    status.textContent = "Paste a deck list first.";
    return;
  }
  status.textContent = "Saving...";
  try {
    const resp = await fetch("/api/import_deck", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name, paste_text: text, bracket }),
    });
    const body = await resp.json();
    if (!resp.ok) {
      // `detail` carries the parser's line-level diagnosis for a
      // malformed Arena/CSV paste — without it the user only sees the
      // generic "could not parse" headline and has no idea which line
      // to fix.
      const detail = body.detail ? ` - ${body.detail}` : "";
      status.textContent = `Error: ${body.error || resp.status}${detail}`;
      return;
    }
    status.textContent = `Created ${body.filename}.`;
    hideModal("new-deck-modal");
    await loadDecks();
  } catch (e) {
    status.textContent = `Network error: ${e.message}`;
  }
}

// FP-014.4 — "Build from scratch". POST /api/build_deck returns a job_id
// immediately (the build hits EDHREC + the lift/steer loops, too slow to
// hold an HTTP connection), then we poll GET /api/build_job/<id> exactly the
// way the propose-swap async flow polls sim jobs. On done we load the freshly
// built deck into the dashboard and render the summary + the optional
// "Tune it" hand-off.
async function buildFromScratch() {
  const commander = $("new-build-commander").value.trim();
  // Optional partner pair (FP-014 second cut): when set the backend builds
  // a two-commander deck (98 main + union color identity). Empty string ->
  // omitted from the payload entirely so the single-commander API shape is
  // untouched.
  const partnerEl = $("new-build-partner");
  const partner = partnerEl ? partnerEl.value.trim() : "";
  const name = $("new-build-name").value.trim();
  const bracket = parseInt($("new-build-bracket").value, 10);
  const noLift = $("new-build-no-lift").checked;
  const noSteer = $("new-build-no-steer").checked;
  const ownedCb = $("new-build-owned");
  // A disabled checkbox (no collection) means owned-bias is inert; send
  // false so the backend doesn't even try to resolve a collection.
  const ownedBias = !!(ownedCb && !ownedCb.disabled && ownedCb.checked);
  const status = $("new-deck-status");
  const summary = $("new-build-summary");
  const btn = $("new-build-run");
  summary.innerHTML = "";
  if (!commander) {
    status.textContent = "Enter a commander name.";
    return;
  }
  status.textContent =
    `Building ${commander}${partner ? " + " + partner : ""} (B${bracket})... seeding from EDHREC.`;
  btn.disabled = true;
  try {
    const postBuild = (overwrite) => fetch("/api/build_deck", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        commander,
        bracket,
        partner: partner || undefined,
        name: name || undefined,
        overwrite: overwrite || undefined,
        options: { no_lift: noLift, no_steer: noSteer, owned_bias: ownedBias },
      }),
    });
    let startResp = await postBuild(false);
    let startBody = await startResp.json();
    if (startResp.status === 409) {
      // A deck with this name and bracket is already on disk. The server
      // replaces it only when asked to, so ask.
      const existing = startBody.filename || "A deck with this name";
      if (!confirm(`${existing} already exists. Replace it with a new build?`)) {
        status.textContent = "Build cancelled. The existing deck was kept.";
        return;
      }
      startResp = await postBuild(true);
      startBody = await startResp.json();
    }
    if (!startResp.ok) {
      // Validation errors (bad bracket / missing commander) come back
      // synchronously before any job is created.
      status.textContent = `Error: ${startBody.error || startResp.status}`;
      return;
    }
    const jobId = startBody.job_id;

    // Poll with a gentle backoff (1s creeping to 4s): a build is usually
    // a handful of seconds, quicker than a pod sim, so start tighter.
    let delay = 1000;
    const result = await new Promise((resolve, reject) => {
      const tick = async () => {
        try {
          const pollResp = await fetch(
            `/api/build_job/${encodeURIComponent(jobId)}`,
          );
          const job = await pollResp.json();
          if (!pollResp.ok) {
            reject(new Error(job.error || `HTTP ${pollResp.status}`));
            return;
          }
          if (job.status === "done") { resolve(job.result); return; }
          if (job.status === "failed") {
            reject(new Error(job.error || "build failed"));
            return;
          }
          delay = Math.min(delay + 500, 4000);
          setTimeout(tick, delay);
        } catch (e) {
          reject(e);
        }
      };
      setTimeout(tick, delay);
    });

    status.textContent = `Built ${result.filename}.`;
    // Refresh the sidebar so the new deck appears, then select it so the
    // dashboard loads it (same path the import flows use). We keep the
    // modal open long enough to render the summary; selecting a deck also
    // closes the modal via selectDeck's own close logic.
    await loadDecks();
    renderBuildSummary(summary, result);
  } catch (e) {
    status.textContent = `Error: ${e.message}`;
  } finally {
    btn.disabled = false;
  }
}

// Render the post-build summary: provenance (seed vs fallback), manabase
// per-color coverage, estimated-vs-target bracket, N synergy swaps, buy-list
// count - plus the "Load deck" and "Load and audit" actions.
function renderBuildSummary(container, result) {
  container.innerHTML = "";
  const s = result.summary || {};
  const mb = s.manabase || {};
  const wrap = el("div", { style: "margin-top: 10px;" });

  wrap.appendChild(el("h4", { style: "margin: 6px 0;" }, `Built: ${result.name}`));

  const facts = [];
  facts.push(`Source: ${s.source || "?"}`);
  facts.push(
    `Colors: ${s.colors || "colorless"} - ${s.nonland_count} nonland / ${s.land_count} land`,
  );
  // Manabase per-color coverage (have/target sources) — the FP-014.2 signal.
  const cov = mb.coverage || {};
  const covStr = Object.keys(cov)
    .map((c) => `${c}:${cov[c].have}/${cov[c].target}`)
    .join("  ");
  if (covStr) facts.push(`Manabase sources (have/target): ${covStr}`);
  if (mb.degraded) facts.push("Manabase degraded to basics-only (land data unavailable).");
  // Bracket estimate vs target.
  if (s.bracket_estimate != null) {
    const verdict = s.bracket_estimate === s.bracket_target
      ? "meets target"
      : (s.bracket_estimate < s.bracket_target ? "below target" : "above target");
    facts.push(`Bracket: estimate B${s.bracket_estimate} vs target B${s.bracket_target} (${verdict})`);
  } else {
    facts.push(`Bracket target: B${s.bracket_target}`);
  }
  facts.push(`Synergy (lift) swaps: ${(s.lift_swaps || []).length}`);
  if (s.buy_list && s.buy_list.length) {
    facts.push(`Buy-list (still unowned): ${s.buy_list.length} card(s)`);
  }
  const ul = el("ul", { style: "margin: 4px 0; padding-left: 18px; font-size: 13px;" });
  for (const f of facts) ul.appendChild(el("li", {}, f));
  wrap.appendChild(ul);

  // Actions row.
  const actions = el("div", { style: "margin-top: 8px; display: flex; gap: 8px; flex-wrap: wrap;" });
  // Both buttons show the Decks section first: the Add-deck dialog can
  // be opened from Cards / Rules / Replays, where #dashboard is hidden,
  // and loading a deck into a hidden pane looked like a dead button.
  const showDecksSection = () => {
    const railBtn = document.querySelector('.rail-btn[data-section="decks"]');
    if (railBtn && !railBtn.classList.contains("active")) railBtn.click();
  };
  const loadBtn = el("button", { class: "advise-btn" }, "Load deck");
  loadBtn.addEventListener("click", () => {
    hideModal("new-deck-modal");
    showDecksSection();
    // A null row is fine (the sidebar filter may hide the new deck):
    // selectDeck finds the row by id when it exists.
    selectDeck(result.id, null);
  });
  actions.appendChild(loadBtn);

  // "Load and audit": load the deck and run ONE free heuristic audit on
  // it, whether or not auto-audit-on-load is enabled. It does not start
  // a Forge sim and spends no Anthropic tokens (the button used to be
  // labelled "Tune it (Forge sim)" and promise both). The A/B sim stays
  // a separate, explicit step: Propose changes on the dashboard.
  const tuneBtn = el("button", { class: "advise-btn" }, "Load and audit");
  tuneBtn.title =
    "Load the deck and run the free heuristic audit on it. No Forge sim "
    + "is started and no Anthropic tokens are used; use Propose changes "
    + "on the dashboard to run an A/B sim.";
  tuneBtn.addEventListener("click", () => {
    hideModal("new-deck-modal");
    showDecksSection();
    selectDeck(result.id, null, { improveAfterLoad: true });
  });
  actions.appendChild(tuneBtn);
  wrap.appendChild(actions);

  container.appendChild(wrap);
}

function tile(label, value, sub) {
  const t = el("div", { class: "tile" });
  t.appendChild(el("div", { class: "label" }, label));
  t.appendChild(el("div", { class: "value" }, String(value)));
  if (sub) t.appendChild(el("div", { class: "sub" }, sub));
  return t;
}

// Est. price tile + cheaper-printing savings (ManaFoundry parity).
// `savings` is the dashboard payload's `printing_savings` object:
// {total, count, suggestions: [{card, qty, current_price, current_set,
// cheapest_price, cheapest_set, cheapest_collector, savings}]}.
// Renders the standard price tile, then — only when the backend found
// actual savings — a collapsed <details> whose summary is the
// "Save up to $X" teaser. <details> matches the existing lazy-expand
// pattern (proposed-deck preview, iteration graph): zero JS state,
// keyboard-accessible for free.
function priceTile(t, savings, deferred) {
  // The Est. price NUMBER comes from the core payload (already-cached
  // Scryfall oracle data) and paints immediately. Only the cheaper-
  // printings breakdown is slow — it needs a separate per-card printings
  // cache that is cold for a freshly imported deck — so it lives in its
  // own progressive slot underneath.
  // A short total is labeled, never presented as the whole deck:
  // "N priced non-land cards · M unpriced (partial)" with the unpriced
  // names in the tooltip and a muted list under the tile. "non-land"
  // because the tile's price math skips lands by construction (R4-FU
  // A-11, 2026-10-02): the count must say what it counts.
  const unpriced = t.unpriced_cards || [];
  const partial = !!t.price_partial;
  const sub = t.n_priced_cards != null
    ? `${t.n_priced_cards} priced non-land cards`
      + (partial ? ` - ${t.n_unpriced_cards} unpriced (partial)` : "")
    : null;
  const tl = tile(
    "Est. price",
    t.est_price_usd != null
      ? `${partial ? ">= " : ""}$${t.est_price_usd.toFixed(2)}`
      : "-",
    sub,
  );
  if (partial && unpriced.length) {
    tl.title = "Unpriced: "
      + unpriced.map((u) => `${u.qty} ${u.name} (${u.reason})`).join(", ");
    tl.appendChild(el(
      "div",
      { class: "muted", style: "font-size: 11px; margin-top: 4px;" },
      "Unpriced: " + unpriced.map((u) => u.name).join(", "),
    ));
  }
  const slot = el("div", { id: "dash-section-pricing" });
  tl.appendChild(slot);
  if (deferred) renderSectionSkeleton(slot, "Checking cheaper printings...");
  else renderPricingSavings(slot, savings);
  return tl;
}

// Render the cheaper-printings disclosure into `slot` (empties it
// first). No savings — offline, or nothing worth swapping — leaves the
// slot empty, i.e. the plain tile this used to be.
function renderPricingSavings(slot, savings) {
  slot.innerHTML = "";
  if (!savings || !savings.count || !(savings.suggestions || []).length) {
    return;
  }
  const details = el("details", { style: "margin-top: 6px;" });
  details.appendChild(el(
    "summary",
    { class: "muted", style: "cursor: pointer; font-size: 12px;" },
    `Save up to $${Number(savings.total).toFixed(2)} `
      + `with cheaper printings (${savings.count} `
      + `card${savings.count === 1 ? "" : "s"})`,
  ));
  const ul = el("ul", {
    style: "margin: 6px 0 0; padding-left: 16px; font-size: 12px; "
         + "text-align: left; max-height: 180px; overflow: auto;",
  });
  for (const s of savings.suggestions) {
    // "Card: $9.50 (2xm) → $2.10 (mm2 #43) — save $7.40". Set codes +
    // collector number are exactly what the user types into a store
    // search to find the cheap printing, so they earn their space.
    const qty = s.qty > 1 ? ` x${s.qty}` : "";
    ul.appendChild(el(
      "li", { style: "margin-bottom: 3px;" },
      `${s.card}${qty}: `
        + `$${Number(s.current_price).toFixed(2)}`
        + `${s.current_set ? ` (${s.current_set})` : ""} -> `
        + `$${Number(s.cheapest_price).toFixed(2)}`
        + ` (${s.cheapest_set || "?"}`
        + `${s.cheapest_collector ? ` #${s.cheapest_collector}` : ""})`
        + ` - save $${Number(s.savings).toFixed(2)}`,
    ));
  }
  details.appendChild(ul);
  // WHY (2026-10-02, found by the full-walkthrough lane on a live
  // compare): this renderer was extracted from priceTile() and kept
  // appending to that function's local ``tl`` -- a ReferenceError the
  // moment live pricing reported any cheaper printing, which no
  // offline fixture ever did. The disclosure belongs in ``slot``, the
  // element this function documents itself as rendering into; the
  // error also aborted the caller, which is why the compare's
  // save-iteration block never appeared after it.
  slot.appendChild(details);
}

function panel(title, content) {
  const p = el("section", { class: "panel" });
  p.appendChild(el("h3", {}, title));
  p.appendChild(content);
  return p;
}

// Lift picks panel (ManaFoundry parity — "Lift Web"). `lp` is the
// dashboard payload's `lift_picks` object:
// {corpus_size, band, picks: [{card, score, n_pairs, rationale}],
//  reason}. Returns null when there is nothing to show (backend
// failed, corpus too small, or no candidate cleared the lift bar) so
// the caller can skip the panel entirely — a permanently-empty
// "Lift picks" box would just read as broken. The pick list lives in
// a collapsed <details> matching the priceTile savings pattern: the
// summary is the teaser, expansion costs zero JS state and is
// keyboard-accessible for free.
function liftPicksPanel(lp) {
  if (!lp || !(lp.picks || []).length) return null;
  const wrap = el("div");
  wrap.appendChild(el(
    "p", { class: "muted" },
    `Cards that appear alongside this deck's cards across `
      + `${lp.corpus_size} harvested decks far more often than chance `
      + `(band: ${lp.band}). Lift 2.0 = together twice as often as `
      + `popularity alone predicts.`,
  ));
  const details = el("details", { open: "" });
  details.appendChild(el(
    "summary",
    { class: "muted", style: "cursor: pointer; font-size: 12px;" },
    `${lp.picks.length} lift pick${lp.picks.length === 1 ? "" : "s"}`,
  ));
  const ul = el("ul", {
    style: "margin: 6px 0 0; padding-left: 16px; font-size: 12px; "
         + "text-align: left;",
  });
  for (const p of lp.picks) {
    // "Card (score 2.4, 5 pairs): appears with X in 6/8 harvested
    // decks (lift 2.6)" — the rationale string is server-built so the
    // CLI, advisor evidence, and this panel all read identically.
    ul.appendChild(el(
      "li", { style: "margin-bottom: 3px;" },
      `${p.card} (score ${Number(p.score).toFixed(2)}, `
        + `${p.n_pairs} pair${p.n_pairs === 1 ? "" : "s"}): `
        + `${p.rationale}`,
    ));
  }
  details.appendChild(ul);
  wrap.appendChild(details);
  return panel("Lift picks", wrap);
}

// `avgCmc` is stat_tiles.avg_cmc, the same number the "Avg CMC" tile
// shows. It used to be recomputed here from the curve buckets, where
// every 6+ card counts as exactly 6, so a deck with 8- and 9-drops
// showed two different averages on one screen.
function curveBars(curve, avgCmc) {
  const wrap = el("div");
  const bars = el("div", { class: "curve-bars" });
  const max = Math.max(1, ...curve.map(([_, c]) => c));
  const total = curve.reduce((s, [, c]) => s + c, 0);
  for (const [bucket, count] of curve) {
    const bar = el("div", { class: "curve-bar" });
    bar.style.height = `${Math.round((count / max) * 100)}%`;
    bar.title = `CMC ${bucket >= 6 ? "6+" : bucket}: ${countNoun(count, "card")} (${
      total > 0 ? Math.round((count / total) * 100) : 0
    }% of nonland)`;
    bar.appendChild(el("span", { class: "bar-count" }, String(count)));
    bars.appendChild(bar);
  }
  const labels = el("div", { class: "curve-labels" });
  for (const [bucket] of curve) {
    labels.appendChild(el("span", {}, bucket >= 6 ? "6+" : String(bucket)));
  }
  wrap.appendChild(bars);
  wrap.appendChild(labels);
  // Average CMC summary line.
  const avg = (typeof avgCmc === "number" && total > 0)
    ? avgCmc.toFixed(2) : "-";
  wrap.appendChild(el(
    "p", { class: "muted" },
    `Avg nonland CMC: ${avg}  -  Total: ${countNoun(total, "nonland card")}`,
  ));
  return wrap;
}

// Wire all modal + topbar handlers.
document.addEventListener("DOMContentLoaded", () => {
  // Propose-swap modal.
  const closeBtn = $("propose-close");
  if (closeBtn) closeBtn.addEventListener("click", closeProposeModal);
  const runBtn = $("propose-run");
  if (runBtn) runBtn.addEventListener("click", runProposeSwap);

  // Live time hint: recompute the ETA whenever the game count or mode
  // changes (radios are static markup, so bind once here).
  document.querySelectorAll('input[name="games"], input[name="mode"]')
    .forEach((r) => r.addEventListener("change", updateGamesEta));
  // R3 C-11: label each Games option with this host's real pod total.
  loadSimSettings();
  // R4 A-06: the labels depend on the mode (1v1 has no pods), so
  // recompute them from the cached settings when the mode changes.
  document.querySelectorAll('input[name="mode"]')
    .forEach((r) => r.addEventListener("change", () => applySimSettings(_simSettings)));

  // FP-007 topbar card lookup: submit -> card-reference overlay.
  const cardForm = $("card-search-form");
  if (cardForm) {
    cardForm.addEventListener("submit", (e) => {
      e.preventDefault();
      const input = $("card-search-input");
      if (input && input.value.trim()) openCardReference(input.value);
    });
  }

  // Generic modal-close buttons (Add-deck modal + Alert modal).
  document.querySelectorAll("[data-close]").forEach((btn) => {
    btn.addEventListener("click", () => {
      requestCloseModal(btn.dataset.close);
    });
  });
  const saveDeckBtn = $("propose-save-deck");
  if (saveDeckBtn) saveDeckBtn.addEventListener("click", saveProposedListToDeck);

  // Mobile drawer: hamburger toggles it; the scrim (and Escape, below)
  // close it. Selecting a deck also closes it (see selectDeck).
  const drawerToggle = $("btn-drawer-toggle");
  if (drawerToggle) drawerToggle.addEventListener("click", toggleDrawer);
  const drawerScrim = $("drawer-scrim");
  if (drawerScrim) drawerScrim.addEventListener("click", closeDrawer);

  // ESC closes any open modal (and the mobile drawer). Through
  // requestCloseModal, so unsaved edits get a confirm first.
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      ["propose-modal", "new-deck-modal", "alert-modal"].forEach(requestCloseModal);
      closeDrawer();
    }
  });

  // Backdrop click closes - but only a click that both STARTED and
  // ended on the backdrop. Dragging a text selection out of the dialog
  // and releasing over the backdrop also fires a click whose target is
  // the backdrop, and that used to close the editor and lose the edits.
  document.querySelectorAll(".modal-backdrop").forEach((bd) => {
    let pressStartedOnBackdrop = false;
    bd.addEventListener("pointerdown", (e) => {
      pressStartedOnBackdrop = e.target === bd;
    });
    bd.addEventListener("click", (e) => {
      const started = pressStartedOnBackdrop;
      pressStartedOnBackdrop = false;
      if (e.target === bd && started) requestCloseModal(bd);
    });
  });

  // Topbar buttons.
  const gcBtn = $("btn-game-changers");
  if (gcBtn) gcBtn.addEventListener("click", showGameChangersAlert);
  const illegalBtn = $("btn-illegal");
  if (illegalBtn) illegalBtn.addEventListener("click", showIllegalAlert);
  const newDeckBtn = $("btn-new-deck");
  if (newDeckBtn) newDeckBtn.addEventListener("click", openNewDeckModal);

  // Auto-audit-on-load toggle (Tier-2 #2.2). Persists to
  // localStorage; default on. When off, selecting a deck loads the
  // dashboard without firing the background heuristic audit.
  const autoAuditToggle = $("auto-audit-toggle");
  if (autoAuditToggle) {
    autoAuditToggle.checked = getAutoAuditPref();
    autoAuditToggle.addEventListener("change", () => {
      setAutoAuditPref(autoAuditToggle.checked);
    });
  }

  // New-deck modal: tab switching + import buttons.
  document.querySelectorAll(".tab").forEach((t) => {
    t.addEventListener("click", () => switchTab(t.dataset.tab));
  });
  const moxImport = $("new-mox-import");
  if (moxImport) moxImport.addEventListener("click", importMoxfield);
  const pasteCreate = $("new-paste-create");
  if (pasteCreate) pasteCreate.addEventListener("click", createPasteDeck);
  const bulkImport = $("new-bulk-import");
  if (bulkImport) bulkImport.addEventListener("click", bulkImportFromTextarea);
  const buildRun = $("new-build-run");
  if (buildRun) buildRun.addEventListener("click", buildFromScratch);
  // Deck-sidebar filter / type / sort controls.
  wireDeckFilters();
});

loadHealth();
loadDecks();
loadServerConfig();
// The Settings dialog (settings.js) announces a successful save.
document.addEventListener("cb:config-saved", (e) => {
  if (e.detail && typeof e.detail === "object") _serverConfig = e.detail;
  else loadServerConfig();
});
// Re-attach to A/B sim jobs started before a reload of this tab.
_restoreSimRuns();

// Refresh the topbar health badge every 60s so the Forge-version
// staleness indicator updates when the user installs a new Forge
// jar without reloading the page. Also picks up forge_py
// correlation-log growth + deck-count changes for free since
// loadHealth re-fetches all three endpoints. Tier-2 issue #2.4
// from the 2026-05-13 ranked list.
//
// 60s is a deliberate trade-off: short enough that an operator who
// drops a new Forge jar sees the badge update within a minute,
// long enough that the polling cost is negligible (3 cheap JSON
// endpoints, all served from cache after warm-up).
const _HEALTH_REFRESH_MS = 60_000;
setInterval(() => { loadHealth(); }, _HEALTH_REFRESH_MS);
