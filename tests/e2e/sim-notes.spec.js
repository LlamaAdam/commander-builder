// Smoke — THE THREE SIM NOTES REACH THE PAGE (2026-12-26).
//
// An A/B result carries three notes that change how it should be read:
//
//   * how many games Forge's own clock stopped (counted as draws);
//   * the weak-evidence caution: the swap touches a counterspell, a
//     board wipe or a combo piece, which Forge's AI plays poorly
//     (sim_evidence);
//   * whether each ADDED card was actually played in the sims, and
//     "NOT TESTED" when one never was (sim_card_use).
//
// The other smokes replay a prepared report through mocked sim
// endpoints, so they cannot show that a real result reaches the page.
// This one mocks nothing in the browser: it posts to the real
// /api/propose_swap_async, polls the real /api/sim_job, and the server
// runs the real compare(). Only the Forge process is replaced, by a
// replay of real Forge output committed under tests/fixtures (see "The
// real A/B replay" in tests/e2e/server.py for exactly what is and is
// not real: the lists, the card text and the game logs are; the pairing
// is not, so nothing here asserts on who won).

const { test, expect } = require("@playwright/test");
const { DECKS, gotoApp, proposedSimNotesList, selectDeck } = require("./fixtures");

test.beforeEach(async ({ page }) => {
  await gotoApp(page);
  await selectDeck(page, DECKS.simNotes);
});

/** Propose the real list and wait for the real result to render. */
async function runRealSim(page) {
  await page.getByRole("button", { name: "Propose changes" }).click();
  await expect(page.locator("#propose-modal")).toBeVisible();
  await expect(page.locator("#propose-text")).toHaveValue(/\[Main\]/);
  await page.locator("#propose-text").fill(proposedSimNotesList());
  await page.locator("#propose-run").click();
  await expect(page.locator(".save-iteration-block")).toBeVisible({
    timeout: 20_000,
  });
}

test("a real A/B result shows the clock-draw row", async ({ page }) => {
  await runRealSim(page);
  const row = page.locator(".propose-result div", {
    hasText: "Stopped by Forge's clock",
  });
  // Two pods of one replayed game each; one of them is the real game
  // Forge stopped at its time limit.
  await expect(row.first()).toContainText("1 (50% of games)");
});

test("a real A/B result shows the weak-evidence caution", async ({ page }) => {
  await runRealSim(page);
  const note = page.locator('[data-sim-note="evidence-caution"]');
  await expect(note).toBeVisible();
  await expect(note).toContainText(
    "CAUTION, weak evidence: the swap touches counterspell / board-wipe " +
      "card(s): Hour of Reckoning, Ob Nixilis, the Ascended.",
  );
  await expect(note).toContainText("do not read it as proof on its own");
});

test("a real A/B result says which added cards were never played", async ({
  page,
}) => {
  await runRealSim(page);
  const note = page.locator('[data-sim-note="added-card-use"]');
  await expect(note).toBeVisible();
  await expect(note).toContainText("NOT TESTED: the sims never played");
  await expect(note).toContainText("Omnipresence");
  await expect(note).toContainText("never cast in 2 logged games");
  // The cards that WERE played are listed too, not only the failures.
  const played = page.locator('[data-sim-note="added-card-played"]');
  await expect(played).toContainText("Sungrass Prairie: played in 1 of 2 logged games");
});

test("the save default follows the real result and the note survives a save", async ({
  page,
  request,
}) => {
  await runRealSim(page);
  const block = page.locator(".save-iteration-block");
  // No decisive head-to-head game in the replay: inconclusive.
  await expect(
    block.locator('input[name="save-verdict"][value="inconclusive"]'),
  ).toBeChecked();
  await block.getByRole("button", { name: "Save iteration" }).click();
  const status = block.locator("div.muted").last();
  await expect(status).toContainText("Saved iteration #");
  const id = Number((await status.innerText()).match(/Saved iteration #(\d+)/)[1]);

  // The stored row keeps all three notes (additive sim_report keys).
  const row = await (await request.get(`/api/iteration/${id}`)).json();
  expect(row.sim_report.clock_draws).toBe(1);
  expect(row.sim_report.evidence_caution.weak_evidence).toBe(true);
  expect(row.sim_report.added_card_use.not_tested).toBe(true);
});
