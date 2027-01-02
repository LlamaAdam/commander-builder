// Smoke 8 - BUILD HAND-OFF (round 5, 2027-01-01).
//
// After "Build from scratch" the summary offers two buttons. Two things
// were wrong with them:
//
//   * the second was labelled "Tune it (Forge sim)" and its tooltip
//     promised a Forge sim and Anthropic tokens, but it only ran the
//     free heuristic audit - and with auto-audit on it requested that
//     audit twice;
//   * neither switched the rail back to Decks, so from Cards / Rules /
//     Replays the deck loaded into a hidden dashboard and the button
//     looked dead.
//
// The build itself is intercepted (it needs EDHREC); the job "builds"
// one of the fixture decks, so everything after it is the real page
// against the real routes.

const { test, expect } = require("@playwright/test");
const { DECKS, gotoApp } = require("./fixtures");

async function mockBuild(page) {
  await page.route("**/api/build_deck", (route) =>
    route.fulfill({
      status: 202,
      contentType: "application/json",
      body: JSON.stringify({ job_id: "smoke-build-1" }),
    }),
  );
  await page.route("**/api/build_job/**", (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        status: "done",
        result: {
          id: DECKS.editorPlain,
          name: "Smoke Charlie",
          filename: `${DECKS.editorPlain}.dck`,
          summary: {
            source: "smoke",
            colors: "G",
            nonland_count: 39,
            land_count: 60,
            bracket_target: 3,
            lift_swaps: [],
          },
        },
      }),
    }),
  );
}

/** Build from the Replays section and wait for the summary buttons. */
async function buildFromReplays(page) {
  await page.locator('.rail-btn[data-section="replays"]').click();
  await expect(page.locator("#dashboard")).toBeHidden();
  await page.locator("#btn-new-deck").click();
  await page.locator('.tab[data-tab="build"]').click();
  await page.locator("#new-build-commander").fill("Test Cmdr");
  await page.locator("#new-build-run").click();
  await expect(page.locator("#new-deck-status")).toContainText("Built", {
    timeout: 15_000,
  });
}

test.beforeEach(async ({ page }) => {
  await gotoApp(page);
  await mockBuild(page);
});

test("Load deck from another section shows the Decks dashboard", async ({
  page,
}) => {
  await buildFromReplays(page);
  await page
    .locator("#new-build-summary")
    .getByRole("button", { name: "Load deck" })
    .click();
  await expect(page.locator("#dashboard")).toBeVisible();
  await expect(page.locator("#dashboard .commander-hero")).toBeVisible();
  await expect(page.locator('.rail-btn[data-section="decks"]')).toHaveClass(/active/);
});

test("the second button says what it does and requests exactly one audit", async ({
  page,
}) => {
  // Auto-audit ON: this is the setting under which two requests fired.
  await page.evaluate(() =>
    localStorage.setItem("auto_audit_on_dashboard_load", "1"),
  );
  const streams = [];
  await page.route("**/api/audit/stream**", async (route) => {
    streams.push(route.request().url());
    await route.fulfill({
      status: 200,
      contentType: "text/event-stream",
      body:
        "event: complete\ndata: " +
        JSON.stringify({
          source: "heuristic",
          audit_version: "v3",
          diagnosis: "Stub diagnosis for the build hand-off.",
          added: [],
          removed: [],
          proposed_text: null,
          main_count: 99,
        }) +
        "\n\n",
    });
  });

  await buildFromReplays(page);
  const summary = page.locator("#new-build-summary");
  await expect(summary.getByRole("button", { name: /Tune it/ })).toHaveCount(0);
  const btn = summary.getByRole("button", { name: "Load and audit" });
  await expect(btn).toHaveAttribute("title", /No Forge sim is started/);
  await btn.click();

  await expect(page.locator("#dashboard .commander-hero")).toBeVisible();
  await expect(page.locator("#sug-panel")).toContainText(
    "Stub diagnosis for the build hand-off.",
  );
  expect(streams).toHaveLength(1);
  expect(streams[0]).toContain("source=heuristic");
  // An untagged deck is audited at the bracket its tile shows.
  const tile = await page
    .locator("#dashboard .tile", { hasText: "Bracket" })
    .locator(".value")
    .innerText();
  expect(streams[0]).toContain(`bracket=${tile.trim().charAt(0)}`);
  // The automatic audit does not scroll the page to the audit panel.
  expect(await page.locator("#dashboard").evaluate((n) => n.scrollTop)).toBe(0);
});
