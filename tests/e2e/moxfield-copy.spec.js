// Smoke 9 - THE MOXFIELD PASTE TEXT SAYS WHAT IT LEFT OUT (2027-01-01).
//
// The paste text now holds only the commander(s) and the main deck;
// sideboard and "considering" lines used to be joined into it with no
// headers, so pasting added them to the real Moxfield deck.
// /api/moxfield_format reports what stayed behind (``left_out``,
// ``left_out_note``) and the page shows the note. The route's own
// behaviour is pinned in tests/test_web_app.py; here the response is
// intercepted so the page half can be asserted without a sideboard deck.

const { test, expect } = require("@playwright/test");
const { DECKS, gotoApp, selectDeck } = require("./fixtures");

const NOTE =
  "Left out of the paste text: 2 sideboard line(s), 1 considering line(s). " +
  "The text holds only the commander(s) and the main deck, so pasting it " +
  "does not add those cards to the Moxfield deck.";

async function mockFormat(page, body) {
  await page.route("**/api/moxfield_format**", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify(body),
    });
  });
}

test.beforeEach(async ({ page }) => {
  await gotoApp(page);
  await selectDeck(page, DECKS.verdict);
});

test("the page shows how many sideboard and considering lines were left out", async ({
  page,
}) => {
  await mockFormat(page, {
    deck: DECKS.verdict,
    text: "1 Test Cmdr\n60 Forest\n39 Cultivate",
    left_out: { sideboard: 2, considering: 1 },
    left_out_note: NOTE,
  });

  await page.getByRole("button", { name: "Copy to Moxfield" }).click();

  // Either the clipboard write worked (the note is in the status toast)
  // or the manual-copy dialog opened (the note is above the text box).
  const shown = page
    .locator("#toast-live, #moxfield-left-out")
    .filter({ hasText: "Left out of the paste text: 2 sideboard line(s)" });
  await expect(shown.first()).toBeAttached();
});

test("a deck with nothing left out shows no such note", async ({ page }) => {
  await mockFormat(page, {
    deck: DECKS.verdict,
    text: "1 Test Cmdr\n60 Forest\n39 Cultivate",
    left_out: {},
    left_out_note: null,
  });

  await page.getByRole("button", { name: "Copy to Moxfield" }).click();

  const done = page
    .locator("#toast-live, #alert-title")
    .filter({ hasText: /Copied to clipboard|Copy this text manually/ });
  await expect(done.first()).toBeAttached();
  await expect(page.locator("#moxfield-left-out")).toHaveCount(0);
  await expect(page.locator("#toast-live")).not.toContainText("Left out");
});
