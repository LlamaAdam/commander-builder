// FP-011 Settings panel — drives GET/PUT /api/config, plus the card
// collection (GET/PUT /api/collection).
//
// The Anthropic token is never returned by the server, so the key field
// starts blank and a "(set · …last4)" hint shows whether one is stored.
// Leaving it blank on save keeps the existing token; typing a new value
// replaces it. Non-secret fields round-trip normally.
//
// The collection follows the same blank-means-keep convention as the
// token, for a different reason: the server never echoes the full list
// (it can be tens of thousands of lines), only a "(N cards)" headline.
// Pasting a new list replaces the whole collection; the explicit Clear
// button unregisters it (blank + Save must NOT clear, or every settings
// save would wipe the collection).
(function () {
  "use strict";

  function $(id) { return document.getElementById(id); }

  var dialog = $("settings-dialog");
  if (!dialog) { return; }

  var statusEl = $("settings-status");
  // True once GET /api/config has filled the form. Until then the
  // non-secret fields are blank because nothing was loaded, not because
  // the user cleared them, so a Save must not send them as "clear".
  var configLoaded = false;

  function setStatus(msg, isError) {
    statusEl.textContent = msg || "";
    // var(--bad) #f07a7a is 6.45:1 on the dialog's var(--panel)
    // background; the old #c0392b computed 3.20:1 there (below the
    // WCAG AA 4.5:1 floor once the dialog picked up the dark theme).
    statusEl.style.color = isError ? "var(--bad)" : "";
  }

  // Populate the form from the redacted config payload.
  function fillForm(cfg) {
    cfg = cfg || {};
    $("settings-api-key").value = ""; // never prefill a secret
    var keyState = $("settings-key-state");
    if (cfg.anthropic_api_key_set) {
      keyState.textContent = "(set · " + (cfg.anthropic_api_key_hint || "…") + ")";
    } else {
      keyState.textContent = "(not set)";
    }
    $("settings-bracket").value = cfg.default_bracket != null ? cfg.default_bracket : "";
    $("settings-model").value = cfg.model || "";
    $("settings-moxfield").value = cfg.moxfield_user || "";
  }

  // Reflect the server-side collection registration: only the
  // "(N cards)" headline changes (the list itself is never echoed back).
  //
  // WHY the textarea is NOT cleared here (2026-10-02, found by the
  // full-walkthrough lane, CI run 37051424339): openSettings() refreshes
  // this state asynchronously, and this function used to blank the
  // textarea on every refresh -- so a paste made before that GET
  // returned was silently wiped and Save saw an empty box, i.e. the
  // collection was never imported. The textarea is cleared only after
  // a successful import or clear (``clearCollectionText``), when the
  // text has actually been consumed.
  function fillCollectionState(state) {
    var stateEl = $("settings-collection-state");
    if (state && state.configured) {
      stateEl.textContent = "(" + state.count + " cards)";
    } else {
      stateEl.textContent = "(not set)";
    }
  }

  // Parse a JSON answer, rejecting on a non-2xx status so an error body
  // is never mistaken for the payload.
  function okJson(r) {
    if (!r.ok) { throw new Error("HTTP " + r.status); }
    return r.json();
  }

  function refreshCollectionState() {
    fetch("/api/collection")
      .then(okJson)
      .then(fillCollectionState)
      .catch(function () { /* leave whatever headline is showing */ });
  }

  // Forget what was typed but not saved. Runs on every close of the
  // dialog (Cancel, Escape, after a save): an abandoned collection paste
  // used to sit in the box and get imported by the NEXT Save, replacing
  // the whole registered collection. Deliberately not done on a state
  // refresh (see fillCollectionState).
  function discardUnsavedInput() {
    $("settings-collection").value = "";
    $("settings-api-key").value = "";
  }

  function openSettings() {
    setStatus("loading...", false);
    configLoaded = false;
    fetch("/api/config")
      .then(okJson)
      .then(function (cfg) {
        fillForm(cfg);
        configLoaded = true;
        // config_error: the server could not read the saved settings
        // (a damaged file, say) and is showing defaults. Say so rather
        // than present the defaults as what was saved.
        if (cfg && cfg.config_error) { setStatus(String(cfg.config_error), true); }
        else { setStatus("", false); }
      })
      .catch(function () { setStatus("could not load config", true); });
    refreshCollectionState();
    if (typeof dialog.showModal === "function") {
      dialog.showModal();
    } else {
      dialog.setAttribute("open", "");
    }
  }

  function closeSettings() {
    if (typeof dialog.close === "function") { dialog.close(); }
    else { dialog.removeAttribute("open"); discardUnsavedInput(); }
  }

  // Build a sparse update: only send fields the user actually set.
  // Empty string for a non-secret field means "clear it"; empty key
  // field means "leave the token unchanged" (so we omit it).
  function collectUpdate() {
    var update = {};
    var key = $("settings-api-key").value.trim();
    if (key) { update.anthropic_api_key = key; }

    var bracket = $("settings-bracket").value.trim();
    if (bracket !== "") { update.default_bracket = parseInt(bracket, 10); }

    // Only when the form was actually filled from the server: a blank
    // field after a failed load is not the user asking to clear it.
    if (configLoaded) {
      update.model = $("settings-model").value.trim();
      update.moxfield_user = $("settings-moxfield").value.trim();
    }
    return update;
  }

  // PUT the pasted collection when the textarea is non-blank. Returns
  // a promise resolving true on success / nothing-to-do, false on a
  // rejected paste (the save flow then keeps the dialog open so the
  // user can fix the offending line the 400 body names).
  function saveCollectionIfPasted() {
    var text = $("settings-collection").value;
    if (!text.trim()) { return Promise.resolve(true); }
    return fetch("/api/collection", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text: text }),
    })
      .then(function (r) {
        return r.json().then(function (body) { return { ok: r.ok, body: body }; });
      })
      .then(function (res) {
        if (!res.ok) {
          setStatus(res.body.error || "collection import failed", true);
          return false;
        }
        $("settings-collection").value = "";  // consumed -- see fillCollectionState
        fillCollectionState(res.body);
        return true;
      })
      .catch(function () {
        setStatus("collection import failed", true);
        return false;
      });
  }

  function clearCollection() {
    setStatus("clearing collection...", false);
    fetch("/api/collection", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text: "" }),
    })
      .then(okJson)
      .then(function (body) {
        $("settings-collection").value = "";
        fillCollectionState(body);
        setStatus("collection cleared", false);
      })
      .catch(function () { setStatus("could not clear collection", true); });
  }

  function saveSettings() {
    setStatus("saving...", false);
    fetch("/api/config", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(collectUpdate()),
    })
      .then(function (r) {
        return r.json().then(function (body) {
          return { ok: r.ok, status: r.status, body: body };
        });
      })
      .then(function (res) {
        if (!res.ok) {
          var detail = (res.body.details && res.body.details.join("; ")) ||
                       res.body.error ||
                       (res.status === 409
                         ? "not saved: the settings file could not be " +
                           "updated safely; close Settings, reopen it " +
                           "and try again"
                         : "save failed");
          setStatus(detail, true);
          return;
        }
        fillForm(res.body.config);
        configLoaded = true;
        // Tell app.js, which honours the saved model and default bracket.
        document.dispatchEvent(
          new CustomEvent("cb:config-saved", { detail: res.body.config }));
        // Collection rides the same Save button but its own endpoint —
        // only close the dialog when BOTH writes succeeded, so a bad
        // CSV row's 400 message stays visible for fixing.
        saveCollectionIfPasted().then(function (collectionOk) {
          if (!collectionOk) { return; }
          setStatus("saved", false);
          setTimeout(closeSettings, 600);
        });
      })
      .catch(function () { setStatus("save failed", true); });
  }

  // Native <dialog> fires "close" for every way of closing it, including
  // Escape, which never reaches closeSettings().
  dialog.addEventListener("close", discardUnsavedInput);

  var btn = $("btn-settings");
  if (btn) { btn.addEventListener("click", openSettings); }
  var cancel = $("settings-cancel");
  if (cancel) { cancel.addEventListener("click", closeSettings); }
  var save = $("settings-save");
  if (save) { save.addEventListener("click", saveSettings); }
  var clearColl = $("settings-collection-clear");
  if (clearColl) { clearColl.addEventListener("click", clearCollection); }
})();
