// Smoke — COMMANDER BRACKET RULES OF 2026-12-14.
//
// WotC's Commander Brackets Beta Update of 2026-12-14 renamed the
// brackets, sorted every Game Changer into one of five categories, and
// barred the Permanent Fast Mana category from Bracket 3. Three things a
// Python route test cannot see, because they only exist once the browser
// has rendered them:
//
// 1. The legality banner names the offending card on a [B3] deck that
//    holds one ("Gaea's Cradle is Permanent Fast Mana — not allowed in
//    Bracket 3 since 2026-12-14").
// 2. The Game Changers modal shows each in-deck card's CATEGORY, repeats
//    the by-name breach, and groups the full list under the five
//    category headings. That rendering lives in bracket_rules_ui.js, a
//    sibling script app.js calls — a missing <script> tag or a renamed
//    function is a ReferenceError here and nowhere else.
// 3. The bracket pickers carry the new names (3 is "Clash").
//
// The deck is seeded by tests/e2e/server.py; every response is from the
// real routes over the bundled Game Changers list (the fixture server
// has no network, so the WotC scrape degrades to it).

const { test, expect } = require("@playwright/test");
const { DECKS, gotoApp, selectDeck } = require("./fixtures");

const BREACH =
  "Gaea's Cradle is Permanent Fast Mana — not allowed in Bracket 3 " +
  "since 2026-12-14";

test("a [B3] deck holding fast mana is flagged by name in the banner", async ({
  page,
}) => {
  await gotoApp(page);
  await selectDeck(page, DECKS.fastMana);

  const banner = page.locator("#dashboard .legality-banner");
  await expect(banner).toBeVisible();
  await expect(banner.locator(".pill.warn")).toContainText("2 Game Changers");
  await expect(banner.locator(".pill.bad", { hasText: BREACH })).toBeVisible();
  // The pill's tooltip carries each card's category.
  const title = await banner
    .locator(".pill.warn", { hasText: "Game Changers" })
    .getAttribute("title");
  expect(title).toContain("Gaea's Cradle — Permanent Fast Mana");
  expect(title).toContain("Rhystic Study — Resource Advantage");
});

test("a [B3] deck without fast mana shows no bracket breach", async ({
  page,
}) => {
  await gotoApp(page);
  await selectDeck(page, DECKS.verdict);
  const banner = page.locator("#dashboard .legality-banner");
  await expect(banner).toBeVisible();
  await expect(banner.locator(".pill.bad", { hasText: "Permanent Fast Mana" }))
    .toHaveCount(0);
});

test("the Game Changers modal shows categories and the breach", async ({
  page,
}) => {
  const errors = [];
  page.on("pageerror", (e) => errors.push(String(e)));
  await gotoApp(page);
  await selectDeck(page, DECKS.fastMana);

  await page.locator("#btn-game-changers").click();
  const body = page.locator("#alert-body");
  await expect(page.locator("#alert-title")).toHaveText("Game Changers");
  await expect(body).toContainText("59 cards, in five categories");
  await expect(body).toContainText("Bracket 3 (Clash) up to three");

  // In-deck cards, each with its category; fast mana is the warn pill.
  await expect(body.locator(".pill.warn", { hasText: "2 in this deck" }))
    .toBeVisible();
  const cradle = body.locator("li", { hasText: "Gaea's Cradle" }).first();
  await expect(cradle.locator('[data-gc-category="Permanent Fast Mana"]'))
    .toHaveClass(/warn/);
  const study = body.locator("li", { hasText: "Rhystic Study" }).first();
  await expect(study.locator('[data-gc-category="Resource Advantage"]'))
    .toBeVisible();
  await expect(body.locator(".bracket-warnings")).toContainText(BREACH);

  // The full list, grouped by WotC's five categories in page order.
  await body.locator("summary", { hasText: "Show full Game Changers list" })
    .click();
  const groups = body.locator(".gc-by-category [data-gc-group]");
  await expect(groups).toHaveText([
    "Disruption (17)",
    "Tutors (15)",
    "Resource Advantage (11)",
    "Permanent Fast Mana (12)",
    "Combo Pieces (4)",
  ]);
  // The four cards WotC removed are gone from the list.
  await expect(body.locator(".gc-by-category")).not.toContainText(
    "Coalition Victory",
  );
  expect(errors).toEqual([]);
});

test("bracket pickers carry the 2026-12-14 names", async ({ page }) => {
  await gotoApp(page);
  const labels = await page.evaluate(() =>
    [...document.querySelectorAll("select option")]
      .map((o) => o.textContent.trim())
      .filter((t) => /^[1-5] — /.test(t)),
  );
  expect(labels.length).toBeGreaterThan(0);
  expect(new Set(labels)).toEqual(new Set([
    "1 — Exhibition",
    "2 — Battlecruiser",
    "3 — Clash",
    "4 — High-Power",
    "5 — Unlimited",
  ]));
});
