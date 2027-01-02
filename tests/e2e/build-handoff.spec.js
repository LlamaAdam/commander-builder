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

// Web-backend contract of this round: POST /api/bulk_import reports a
// deck that is already imported under `duplicates` with `existing_path`,
// and `"refresh": true` re-imports it (`refreshed`, `backup_path`).
test("bulk import names the existing deck of a duplicate and can re-import it", async ({
  page,
}) => {
  const url = "https://archidekt.com/decks/60036";
  const posts = [];
  await page.route("**/api/bulk_import", async (route) => {
    const sent = JSON.parse(route.request().postData() || "{}");
    posts.push(sent);
    const file = `${DECKS.editorPlain}.dck`;
    const body = sent.refresh
      ? {
          total: 1, success_count: 1, duplicate_count: 0, failure_count: 0,
          successes: [{ url, deck_id: "60036", path: `decks/${file}`, refreshed: true, backup_path: `decks/${file}.bak` }],
          duplicates: [], failures: [],
        }
      : {
          total: 1, success_count: 0, duplicate_count: 1, failure_count: 0,
          successes: [],
          duplicates: [{ url, deck_id: "60036", existing_path: `decks/${file}`, reason: "already imported" }],
          failures: [],
        };
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify(body),
    });
  });

  await page.locator("#btn-new-deck").click();
  await page.locator('.tab[data-tab="bulk"]').click();
  await page.locator("#new-bulk-urls").fill(url);
  await page.locator("#new-bulk-import").click();

  const result = page.locator("#new-bulk-result");
  await expect(result).toContainText(
    `already imported as ${DECKS.editorPlain}.dck`,
  );
  await expect(page.locator("#new-deck-status")).toContainText("1 duplicate,");

  page.once("dialog", (d) => d.accept());
  await result.getByRole("button", { name: "Re-import 1 duplicate" }).click();
  await expect(result).toContainText("re-imported; previous file kept as");
  await expect(result).toContainText(`${DECKS.editorPlain}.dck.bak`);
  expect(posts).toHaveLength(2);
  expect(posts[1]).toMatchObject({ urls: [url], refresh: true });
});
