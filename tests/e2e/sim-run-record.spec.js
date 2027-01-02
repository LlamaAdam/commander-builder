// Smoke 7 - THE A/B RUN OUTLIVES THE DIALOG (round 5, 2027-01-01).
//
// A pod sim takes many minutes and the dialog invites the user to close
// it meanwhile. Until this round the result lived only in the dialog's
// DOM and the job id in a local variable, so:
//
//   * reopening the dialog wiped a finished result (and its Save block);
//   * switching decks stopped the polling for good, and coming back let
//     a second Forge run start beside the first;
//   * one failed poll request ended polling permanently;
//   * crashed and timed-out pods were never shown, so a half-run result
//     read as a full-strength one;
//   * "Kept (apply changes)" promised a deck write that no code made.
//
// The sim endpoints are intercepted here (as in verdict-save.spec.js),
// with a job that stays "running" until the test releases it. The report
// is the prepared split_21_20 fixture the server writes at boot; the
// pod-failure test only overrides its pod counters.

const { test, expect } = require("@playwright/test");
const {
  DECKS,
  cssEscape,
  gotoApp,
  selectDeck,
  simFixtures,
} = require("./fixtures");

const FIXTURES = simFixtures();

/**
 * Intercept the async sim contract with a job the test finishes by
 * hand. ``failFirstPolls`` aborts that many poll requests first, the
 * way a dropped connection would.
 */
async function mockSlowSim(page, report, { failFirstPolls = 0 } = {}) {
  const state = { done: false, starts: 0, polls: 0, startBody: null };
  await page.route("**/api/propose_swap_async", async (route) => {
    state.starts += 1;
    state.startBody = JSON.parse(route.request().postData() || "{}");
    await route.fulfill({
      status: 202,
      contentType: "application/json",
      body: JSON.stringify({ job_id: "smoke-slow-job" }),
    });
  });
  await page.route("**/api/sim_job/**", async (route) => {
    state.polls += 1;
    if (state.polls <= failFirstPolls) {
      await route.abort("connectionreset");
      return;
    }
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify(
        state.done
          ? { status: "done", report }
          : { status: "running", progress: { pods_done: 1, pods_total: 4 } },
      ),
    });
  });
  return state;
}

async function openPropose(page) {
  await page.getByRole("button", { name: "Propose changes" }).click();
  await expect(page.locator("#propose-modal")).toBeVisible();
  await expect(page.locator("#propose-text")).toHaveValue(/\[Main\]/);
}

/** Edit the list (so the run has something to compare) and start it. */
async function startRun(page) {
  await openPropose(page);
  const original = await page.locator("#propose-text").inputValue();
  const edited = original
    .replace("60 Forest", "59 Forest")
    .replace("39 Cultivate", "40 Cultivate");
  expect(edited).not.toBe(original);
  await page.locator("#propose-text").fill(edited);
  await page.locator("#propose-run").click();
  await expect(page.locator("#propose-status")).toContainText("Running");
  return edited;
}

test.beforeEach(async ({ page }) => {
  await gotoApp(page);
  await selectDeck(page, DECKS.verdict);
});

test("a result that arrives while the dialog is closed is there on reopen", async ({
  page,
}) => {
  const sim = await mockSlowSim(page, FIXTURES.split_21_20);
  const submitted = await startRun(page);

  // Closing mid-run must not ask to discard anything: the submitted
  // list is kept with the run.
  await page.locator("#propose-close").click();
  await expect(page.locator("#propose-modal")).toBeHidden();

  sim.done = true;
  // The finished run announces itself while its dialog is closed.
  await expect(page.locator("#toast-live")).toContainText("A/B sim for", {
    timeout: 20_000,
  });

  await openPropose(page);
  await expect(page.locator("#propose-result .propose-winner")).toBeVisible();
  await expect(page.locator(".save-iteration-block")).toBeVisible();
  await expect(page.locator("#propose-status")).toHaveText(/^Done\./);
  // The box shows the list that was simulated, not the on-disk deck.
  await expect(page.locator("#propose-text")).toHaveValue(submitted);
  await expect(page.locator("#propose-run")).toBeEnabled();
  expect(sim.starts).toBe(1);
});

test("switching decks mid-run keeps polling and blocks a second run", async ({
  page,
}) => {
  const sim = await mockSlowSim(page, FIXTURES.split_21_20);
  await startRun(page);
  await page.locator("#propose-close").click();

  // Another deck: its own dialog is free to run, and shows no result.
  await selectDeck(page, DECKS.editorPlain);
  await openPropose(page);
  await expect(page.locator("#propose-run")).toBeEnabled();
  await expect(page.locator("#propose-result")).toBeEmpty();
  await page.locator("#propose-close").click();

  // Back on the first deck while its job is still running: the button
  // stays off, so a second Forge run cannot start beside the first.
  await selectDeck(page, DECKS.verdict);
  await openPropose(page);
  await expect(page.locator("#propose-run")).toBeDisabled();
  await expect(page.locator("#propose-status")).toContainText("Running");

  const pollsBefore = sim.polls;
  sim.done = true;
  await expect(page.locator(".save-iteration-block")).toBeVisible({
    timeout: 20_000,
  });
  expect(sim.polls).toBeGreaterThan(pollsBefore);
  expect(sim.starts).toBe(1);
});

test("one failed poll request does not end the run", async ({ page }) => {
  const sim = await mockSlowSim(page, FIXTURES.split_21_20, {
    failFirstPolls: 1,
  });
  sim.done = true;
  await startRun(page);
  await expect(page.locator(".save-iteration-block")).toBeVisible({
    timeout: 20_000,
  });
  expect(sim.polls).toBeGreaterThanOrEqual(2);
  await expect(page.locator("#propose-status")).toHaveText(/^Done\./);
});

test("crashed and timed-out pods are shown with their reasons", async ({
  page,
}) => {
  const report = {
    ...FIXTURES.split_21_20,
    failed_pods: 2,
    timed_out_pods: 1,
    excluded_games: 20,
    pod_failures: [
      { pod_index: 2, reason: "Forge exited early", returncode: 1, timed_out: false },
      { pod_index: 3, reason: "no output before the pod timeout", returncode: null, timed_out: true },
    ],
  };
  const sim = await mockSlowSim(page, report);
  sim.done = true;
  await startRun(page);
  await expect(page.locator(".save-iteration-block")).toBeVisible({
    timeout: 20_000,
  });

  const banner = page.locator('[data-sim-note="pod-failures"]');
  await expect(banner).toBeVisible();
  await expect(banner).toHaveAttribute("role", "alert");
  await expect(banner).toContainText("2 pods of 4 did not finish (1 timed out)");
  await expect(banner).toContainText("20 games left out of the counts");
  await expect(banner).toContainText("Pod 2: Forge exited early (exit code 1)");
  await expect(banner).toContainText("Pod 3: no output before the pod timeout");
  // pods_completed counts the crashed pods too; the row must not.
  const podsRow = page.locator(".propose-result .row", { hasText: "Pods" });
  await expect(podsRow).toContainText("2 / 4 (2 failed)");
});

test("a clean run shows no pod-failure banner", async ({ page }) => {
  const sim = await mockSlowSim(page, FIXTURES.split_21_20);
  sim.done = true;
  await startRun(page);
  await expect(page.locator(".save-iteration-block")).toBeVisible({
    timeout: 20_000,
  });
  await expect(page.locator('[data-sim-note="pod-failures"]')).toHaveCount(0);
});

test("the verdict labels say a save is log only, and the save carries the simulated list", async ({
  page,
  request,
}) => {
  const sim = await mockSlowSim(page, FIXTURES.split_21_20);
  sim.done = true;
  const submitted = await startRun(page);
  const block = page.locator(".save-iteration-block");
  await expect(block).toBeVisible({ timeout: 20_000 });

  await expect(block).not.toContainText("apply changes");
  await expect(block.locator("label", { hasText: "Kept" })).toContainText(
    "log only - deck file not changed",
  );
  await expect(block.locator('[data-save-help="log-only"]')).toContainText(
    "It does not change the deck file",
  );

  const before = await (
    await request.get(`/api/deck_text?deck=${encodeURIComponent(DECKS.verdict)}`)
  ).json();

  const posted = page.waitForRequest(
    (req) => req.url().includes("/api/save_iteration") && req.method() === "POST",
  );
  await block.locator('input[name="save-verdict"][value="kept"]').check();
  await block.getByRole("button", { name: "Save iteration" }).click();
  const sent = JSON.parse((await posted).postData() || "{}");
  // The list that was simulated, not the on-disk deck.
  expect(sent.deck_snapshot).toBe(submitted);
  expect(sent.deck_id).toBe(DECKS.verdict);

  const status = block.locator("div.muted").last();
  await expect(status).toContainText("Saved iteration #");
  await expect(status).toContainText("The deck file was not changed");
  await expect(status).toHaveAttribute("role", "status");
  const id = Number((await status.innerText()).match(/Saved iteration #(\d+)/)[1]);
  const row = await (await request.get(`/api/iteration/${id}`)).json();
  expect(row.deck_snapshot).toBe(submitted);

  // "Kept" really did not touch the file.
  const after = await (
    await request.get(`/api/deck_text?deck=${encodeURIComponent(DECKS.verdict)}`)
  ).json();
  expect(after.text).toBe(before.text);

  // Reopening shows the run as already saved: no duplicate row.
  await page.locator("#propose-close").click();
  await expect(page.locator("#dashboard .commander-hero")).toBeVisible();
  await openPropose(page);
  await expect(
    page.locator(".save-iteration-block").getByRole("button", { name: "Save iteration" }),
  ).toBeDisabled();
});

test("a second web save names the first as its parent", async ({ page }) => {
  const sim = await mockSlowSim(page, FIXTURES.split_21_20);
  sim.done = true;
  await startRun(page);
  const block = page.locator(".save-iteration-block");
  await expect(block).toBeVisible({ timeout: 20_000 });
  await block.getByRole("button", { name: "Save iteration" }).click();
  const status = block.locator("div.muted").last();
  await expect(status).toContainText("Saved iteration #");
  const firstId = Number((await status.innerText()).match(/Saved iteration #(\d+)/)[1]);

  // An audit-only save right after it must link back to that row.
  await page.locator("#propose-close").click();
  await page.route("**/api/audit/stream**", (route) =>
    route.fulfill({
      status: 200,
      contentType: "text/event-stream",
      body:
        "event: complete\ndata: " +
        JSON.stringify({
          source: "heuristic",
          audit_version: "v3",
          diagnosis: "Stub diagnosis for the parent-link smoke.",
          added: [],
          removed: [],
          proposed_text: null,
          main_count: 99,
        }) +
        "\n\n",
    }),
  );
  await page.getByRole("button", { name: "Run audit" }).click();
  const panel = page.locator("#sug-panel");
  await expect(panel).toContainText("Stub diagnosis for the parent-link smoke.");
  const posted = page.waitForRequest(
    (req) => req.url().includes("/api/save_iteration") && req.method() === "POST",
  );
  await panel.getByRole("button", { name: "Save audit to log (no sim)" }).click();
  const sent = JSON.parse((await posted).postData() || "{}");
  expect(sent.parent_id).toBe(firstId);
});

test("Save list to deck asks first, then writes through the deck_text route", async ({
  page,
}) => {
  await openPropose(page);
  await expect(page.locator("#propose-save-deck")).toBeVisible();
  const original = await page.locator("#propose-text").inputValue();
  const edited = original
    .replace("60 Forest", "59 Forest")
    .replace("39 Cultivate", "40 Cultivate");
  await page.locator("#propose-text").fill(edited);

  // The write is intercepted: this deck is shared with the other smokes.
  const puts = [];
  await page.route("**/api/deck_text**", async (route) => {
    if (route.request().method() !== "PUT") {
      await route.continue();
      return;
    }
    puts.push(JSON.parse(route.request().postData() || "{}"));
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        deck: DECKS.verdict,
        saved: true,
        bracket_tag_unverified: false,
        forge_names: { changed: [], unresolved: [] },
      }),
    });
  });

  // Declined confirm: nothing is sent.
  page.once("dialog", (d) => d.dismiss());
  await page.locator("#propose-save-deck").click();
  await expect(page.locator("#propose-status")).toHaveText("");
  expect(puts).toHaveLength(0);

  // Accepted: one PUT carrying the list in the box; the dialog stays.
  page.once("dialog", (d) => {
    expect(d.message()).toContain("Overwrite the deck file");
    d.accept();
  });
  await page.locator("#propose-save-deck").click();
  await expect(page.locator("#propose-status")).toHaveText("Saved to the deck file.");
  expect(puts).toHaveLength(1);
  expect(puts[0].text).toBe(edited);
  await expect(page.locator("#propose-modal")).toBeVisible();

  // Edit-deck mode has its own Save button; this one is hidden there.
  await page.locator("#propose-close").click();
  await page.getByRole("button", { name: "Edit deck" }).click();
  await expect(page.locator("#propose-title")).toHaveText("Edit deck");
  await expect(page.locator("#propose-save-deck")).toBeHidden();
  await expect(
    page.locator(`#deck-list li[data-id="${cssEscape(DECKS.verdict)}"]`),
  ).toHaveAttribute("aria-current", "true");
});
