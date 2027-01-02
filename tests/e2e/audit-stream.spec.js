// Smoke 5 — THE SSE AUDIT STREAM (R3 W-13, 2026-09-03).
//
// Decision B3 promised "verdict/save/SSE paths"; the four earlier specs
// covered the first two and never touched ``/api/audit/stream``, which
// ``app.js`` drives through ``audit_streaming.js``'s hand-rolled SSE
// reader (fetch + frame parser, because EventSource cannot carry the
// BYO-key header). This spec intercepts the stream in the browser and
// replays a scripted sequence of frames — diagnosis → manabase →
// primary → complete — so the parser, the per-phase progress text and
// the final render are exercised with no advisor, no EDHREC and no
// network. A second test replays an ``error`` frame and checks the
// failure lands in the panel instead of vanishing.
//
// The frames below use the exact wire format ``routes_audit._sse``
// emits (``event: <name>\ndata: <one-line JSON>\n\n``).

const { test, expect } = require("@playwright/test");
const { DECKS, gotoApp, selectDeck } = require("./fixtures");

function sse(event, data) {
  return `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`;
}

/** The minimal ``complete`` payload ``renderAuditResult`` renders. */
function completeBody() {
  return {
    source: "heuristic",
    audit_version: "v3",
    bracket: 3,
    diagnosis: "Stub diagnosis: the stream reached the renderer.",
    weakness_signals: [],
    added: [{ card: "Cultivate", rationale: "stub add", match_pct: 50 }],
    removed: [{ card: "Forest", rationale: "stub cut" }],
    proposed_text: "[Main]\n59 Forest\n41 Cultivate\n",
    warning: null,
    salt_warning: null,
    deck_score: null,
    deck_health: null,
    unknown_card_count: 0,
    protected_cards: [],
    main_count: 99,
    basics_padded: 0,
    average_deck_preview: null,
    combo_assessment: null,
    original_price_usd: null,
    proposed_price_usd: null,
  };
}

async function mockStream(page, frames) {
  const seen = { urls: [] };
  await page.route("**/api/audit/stream**", async (route) => {
    seen.urls.push(route.request().url());
    await route.fulfill({
      status: 200,
      contentType: "text/event-stream",
      body: frames.join(""),
    });
  });
  return seen;
}

test.beforeEach(async ({ page }) => {
  await gotoApp(page);
  await selectDeck(page, DECKS.verdict);
});

test("a scripted SSE stream drives the progress phases and the final render", async ({
  page,
}) => {
  const seen = await mockStream(page, [
    sse("diagnosis", { commander_names: ["Test Cmdr"], diagnosis: {} }),
    sse("manabase", { recommendations: [], tribe: null }),
    sse("primary", { source: "heuristic", recommendations: [] }),
    sse("complete", completeBody()),
  ]);

  await page.getByRole("button", { name: "Run audit" }).click();

  const panel = page.locator("#sug-panel");
  // The final render replaces the progress paragraph; the stream is
  // replayed in one chunk, so assert on the END state and on the
  // request that produced it.
  await expect(panel.locator("h3")).toHaveText("Audit - full proposed deck");
  await expect(panel).toContainText("Stub diagnosis: the stream reached the renderer.");
  await expect(panel).toContainText("Cultivate");
  expect(seen.urls).toHaveLength(1);
  expect(seen.urls[0]).toContain("/api/audit/stream?deck=");
  expect(seen.urls[0]).toContain(encodeURIComponent(DECKS.verdict));
  expect(seen.urls[0]).toContain("source=heuristic");
});

test("an error frame ends the stream and the panel says why", async ({
  page,
}) => {
  await mockStream(page, [
    sse("diagnosis", { commander_names: ["Test Cmdr"], diagnosis: {} }),
    sse("error", { error: "stub advisor failure", detail: "RuntimeError" }),
  ]);

  await page.getByRole("button", { name: "Run audit" }).click();

  const panel = page.locator("#sug-panel");
  await expect(panel).toContainText("Audit failed: stub advisor failure");
  // A failed stream must never leave the "Generating…" status behind.
  await expect(panel).not.toContainText("Generating ideal deck");
});

test("a stream that ends without a complete frame is reported, not hung", async ({
  page,
}) => {
  await mockStream(page, [
    sse("diagnosis", { commander_names: ["Test Cmdr"], diagnosis: {} }),
    sse("manabase", { recommendations: [], tribe: null }),
  ]);

  await page.getByRole("button", { name: "Run audit" }).click();

  const panel = page.locator("#sug-panel");
  await expect(panel).toContainText(
    "Audit failed: audit stream ended without complete event",
  );
});

// ---------------------------------------------------------------------
// Round 5 (2027-01-01): the audit result survives a dashboard refresh,
// and says what was filtered.
// ---------------------------------------------------------------------

test("saving the audit to the log keeps the result on screen and starts no second audit", async ({
  page,
}) => {
  // Auto-audit ON for this test: a soft refresh used to wipe the panel
  // and then auto-run a heuristic audit over the result just saved.
  await page.evaluate(() =>
    localStorage.setItem("auto_audit_on_dashboard_load", "1"),
  );
  const seen = await mockStream(page, [sse("complete", completeBody())]);

  await page.getByRole("button", { name: "Run audit" }).click();
  const panel = page.locator("#sug-panel");
  await expect(panel).toContainText("Stub diagnosis: the stream reached the renderer.");
  expect(seen.urls).toHaveLength(1);

  const refreshed = page.waitForResponse((r) =>
    r.url().includes("/api/dashboard/core"),
  );
  await panel.getByRole("button", { name: "Save audit to log (no sim)" }).click();
  const status = panel.locator('span[role="status"]');
  await expect(status).toContainText("Saved audit #");
  await refreshed;
  // The refresh has re-rendered the dashboard (the new row is listed)...
  await expect(
    page.locator("#dashboard section.panel", { hasText: "Iteration history" }),
  ).toBeVisible();
  // ...and the audit, with its confirmation, is still there.
  await expect(panel).toContainText("Stub diagnosis: the stream reached the renderer.");
  await expect(status).toContainText("Saved audit #");
  expect(seen.urls).toHaveLength(1);
});

test("an Edit-deck save keeps the audit and marks it as describing the earlier list", async ({
  page,
}) => {
  await mockStream(page, [sse("complete", completeBody())]);
  await page.getByRole("button", { name: "Run audit" }).click();
  const panel = page.locator("#sug-panel");
  await expect(panel).toContainText("Stub diagnosis: the stream reached the renderer.");
  await expect(panel.locator(".audit-stale-note")).toHaveCount(0);

  // The write is intercepted: this deck is shared with the other smokes.
  await page.route("**/api/deck_text**", async (route) => {
    if (route.request().method() !== "PUT") {
      await route.continue();
      return;
    }
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ saved: true, bracket_tag_unverified: false }),
    });
  });
  await page.getByRole("button", { name: "Edit deck" }).click();
  await expect(page.locator("#propose-text")).toHaveValue(/\[Main\]/);
  const original = await page.locator("#propose-text").inputValue();
  await page
    .locator("#propose-text")
    .fill(original.replace("60 Forest", "59 Forest").replace("39 Cultivate", "40 Cultivate"));
  await page.locator("#propose-run").click();
  await expect(page.locator("#propose-modal")).toBeHidden();

  await expect(panel.locator(".audit-stale-note")).toContainText(
    "The deck file was saved after this audit ran",
  );
  await expect(panel).toContainText("Stub diagnosis: the stream reached the renderer.");
});

test("filtered adds, the Mode cap and capped popular cards are all disclosed", async ({
  page,
}) => {
  // Card names: the two the fixture decks are made of. The popular-card
  // entries reuse them; only the flags differ.
  const body = {
    ...completeBody(),
    skipped_for_ownership: [{ card: "Cultivate", reason: "not in collection" }],
    curation_mode: "polish",
    popular_missing: [
      // In the add list the page shows: no note.
      { card: "Cultivate", inclusion_pct: 71, role: "ramp", in_recommendations: true },
      // Flagged as recommended by the server, but NOT in the add list
      // (trimmed after the flag was computed): the page must say so.
      { card: "Forest", inclusion_pct: 64, role: "land", in_recommendations: true },
    ],
  };
  await mockStream(page, [sse("complete", body)]);
  await page.getByRole("button", { name: "Run audit" }).click();
  const panel = page.locator("#sug-panel");

  await expect(panel.locator('[data-audit-note="skipped-ownership"]')).toHaveText(
    "Skipped 1 add you do not own (Owned only is on): Cultivate.",
  );
  await expect(panel.locator('[data-audit-note="curation-mode"]')).toContainText(
    "Mode in effect: polish",
  );
  const popular = panel.locator(".popular-missing li");
  await expect(popular.nth(0)).toHaveText("Cultivate: 71% of decks, ramp");
  await expect(popular.nth(1)).toContainText("not in the suggested adds");
});

test("an uncapped audit shows no cap line", async ({ page }) => {
  await mockStream(page, [sse("complete", { ...completeBody(), curation_mode: "free" })]);
  await page.getByRole("button", { name: "Run audit" }).click();
  const panel = page.locator("#sug-panel");
  await expect(panel).toContainText("Stub diagnosis: the stream reached the renderer.");
  await expect(panel.locator('[data-audit-note="curation-mode"]')).toHaveCount(0);
});

test("the audit selects have names and the add row keeps its price on the row", async ({
  page,
}) => {
  const body = completeBody();
  body.added = [{ ...body.added[0], price_usd: 1.5 }];
  await mockStream(page, [sse("complete", body)]);
  await page.getByRole("button", { name: "Run audit" }).click();
  const panel = page.locator("#sug-panel");
  await expect(panel).toContainText("Cultivate");
  for (const name of ["Source:", "Mode:", "Model:"]) {
    await expect(panel.getByRole("combobox", { name })).toBeVisible();
  }
  // Severity pills are coloured outside the alert modal too (the
  // "removed" count is a .pill.bad; --bad is #f07a7a).
  await expect(panel.locator(".pill.bad").first()).toHaveCSS(
    "background-color", "rgb(240, 122, 122)",
  );
  // Badge, text, and ONE end cell holding thumbnail + price.
  const row = panel.locator(".iteration-list .iteration").first();
  await expect(row.locator("> *")).toHaveCount(3);
  // As a fourth grid child the price wrapped to a new line, back under
  // the badge in the first column. Now it sits beside the thumbnail.
  const thumb = await row.locator("img").boundingBox();
  const price = await row.locator(".delta").boundingBox();
  expect(price.x).toBeGreaterThanOrEqual(thumb.x + thumb.width - 1);
  expect(price.y).toBeLessThan(thumb.y + thumb.height);
});

// ---------------------------------------------------------------------
// 2027-01-01: "Refused by the deck rules" is shown on the page. The
// payload's ``skipped_for_rules`` (card, action, reason) was only in the
// text report.
// ---------------------------------------------------------------------

test("the audit panel lists what the deck rules refused", async ({ page }) => {
  const body = completeBody();
  body.skipped_for_rules = [
    { card: "Sol Ring", action: "cut", reason: "Sol Ring is never cut", source: "heuristic" },
    { card: "Forest", action: "add", reason: "already in the deck", source: "claude" },
  ];
  await mockStream(page, [sse("complete", body)]);

  await page.getByRole("button", { name: "Run audit" }).click();

  const note = page.locator('#sug-panel [data-audit-note="skipped-rules"]');
  await expect(note).toBeVisible();
  await expect(note).toContainText("Refused by the deck rules (2):");
  await expect(note.locator("li")).toHaveText([
    "x cut Sol Ring (Sol Ring is never cut)",
    "x add Forest (already in the deck)",
  ]);
});

test("an audit with nothing refused shows no deck-rules note", async ({
  page,
}) => {
  await mockStream(page, [sse("complete", completeBody())]);

  await page.getByRole("button", { name: "Run audit" }).click();

  const panel = page.locator("#sug-panel");
  await expect(panel).toContainText("Stub diagnosis: the stream reached the renderer.");
  await expect(panel.locator('[data-audit-note="skipped-rules"]')).toHaveCount(0);
});
