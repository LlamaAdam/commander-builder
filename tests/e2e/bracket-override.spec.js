// Smoke 8 - THE BRACKET OVERRIDE WINS (owner decision, 2027-01-01).
//
// A deck with a bracket tag in its filename ("[B3]") was audited and
// simulated at the tag even when the Override dropdown of the Bracket
// tile showed another bracket: the page resolved the bracket from the
// filename first. An explicit Override now wins for that deck's audits,
// sims and dashboard; with no Override the tag still decides.
//
// The audit stream and the sim endpoints are intercepted (as in
// audit-stream.spec.js and verdict-save.spec.js), so what is asserted
// is the bracket the PAGE sends. That the routes honour a bracket they
// are sent is pinned in tests/test_web_app.py.

const { test, expect } = require("@playwright/test");
const {
  DECKS,
  gotoApp,
  mockSim,
  runMockedSim,
  selectDeck,
  simFixtures,
} = require("./fixtures");

const FIXTURES = simFixtures();

/** Answer the audit stream with an error frame and record the URLs. */
async function recordAuditUrls(page) {
  const urls = [];
  await page.route("**/api/audit/stream**", async (route) => {
    urls.push(route.request().url());
    await route.fulfill({
      status: 200,
      contentType: "text/event-stream",
      body: `event: error\ndata: ${JSON.stringify({ error: "stub" })}\n\n`,
    });
  });
  return urls;
}

async function pickOverride(page, bracket) {
  const reloaded = page.waitForResponse(
    (r) =>
      r.url().includes("/api/dashboard/core") &&
      r.url().includes(`bracket=${bracket}`),
  );
  await page
    .locator('select[aria-label="Override bracket"]')
    .selectOption(String(bracket));
  await reloaded;
  await expect(page.locator("#dashboard .commander-hero")).toBeVisible();
  await expect(
    page.locator('select[aria-label="Override bracket"]'),
  ).toHaveValue(String(bracket));
}

test.beforeEach(async ({ page }) => {
  await gotoApp(page);
  await selectDeck(page, DECKS.verdict);
});

test("with no Override a [B3] deck is audited and simulated at bracket 3", async ({
  page,
}) => {
  const urls = await recordAuditUrls(page);
  await page.getByRole("button", { name: "Run audit" }).click();
  await expect(page.locator("#sug-panel")).toContainText("Audit failed: stub");
  expect(urls).toHaveLength(1);
  expect(urls[0]).toContain("bracket=3");

  const seen = await mockSim(page, FIXTURES.split_21_20);
  await runMockedSim(page);
  expect(seen.startBody.bracket).toBe(3);
});

test("an explicit Override wins over the [B3] tag for the audit and the sim", async ({
  page,
}) => {
  await pickOverride(page, 4);

  const urls = await recordAuditUrls(page);
  await page.getByRole("button", { name: "Run audit" }).click();
  await expect(page.locator("#sug-panel")).toContainText("Audit failed: stub");
  expect(urls).toHaveLength(1);
  expect(urls[0]).toContain("bracket=4");
  expect(urls[0]).not.toContain("bracket=3");

  const seen = await mockSim(page, FIXTURES.split_21_20);
  await runMockedSim(page);
  expect(seen.startBody.bracket).toBe(4);
});

test("the Override is kept for that deck when it is selected again", async ({
  page,
}) => {
  await pickOverride(page, 4);

  // Another deck is not affected: its dashboard is asked for plainly.
  const other = page.waitForRequest(
    (r) =>
      r.url().includes("/api/dashboard/core") &&
      r.url().includes(encodeURIComponent(DECKS.editorTagged)),
  );
  await selectDeck(page, DECKS.editorTagged);
  expect((await other).url()).not.toContain("bracket=");

  // Back on the first deck the dashboard is asked for at the Override.
  const back = page.waitForRequest(
    (r) =>
      r.url().includes("/api/dashboard/core") &&
      r.url().includes(encodeURIComponent(DECKS.verdict)),
  );
  await selectDeck(page, DECKS.verdict);
  expect((await back).url()).toContain("bracket=4");
  await expect(
    page.locator('select[aria-label="Override bracket"]'),
  ).toHaveValue("4");
});
