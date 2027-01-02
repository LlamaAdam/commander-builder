// Smoke 6 — SETTINGS: a collection pasted right after the dialog opens
// must survive the asynchronous state refresh and be imported on Save.
//
// Found 2026-10-02 by the full-walkthrough lane (CI run 37051424339):
// openSettings() refreshes /api/collection asynchronously, and the
// refresh used to blank the textarea unconditionally, so a paste made
// before the GET returned was wiped and Save imported nothing -- while
// the dialog still said "saved" and closed. The race is forced here by
// delaying the GET until after the paste and the click.

const { test, expect } = require("@playwright/test");
const { gotoApp } = require("./fixtures");

test("a collection pasted before the state refresh returns is still imported on Save", async ({ page }) => {
  await gotoApp(page);
  // Hold the opening GET /api/collection until the paste + Save have happened.
  let releaseGet;
  const held = new Promise((resolve) => { releaseGet = resolve; });
  let gets = 0;
  await page.route("**/api/collection", async (route) => {
    if (route.request().method() === "GET" && gets++ === 0) {
      await held;
    }
    await route.continue();
  });
  const putSeen = page.waitForRequest(
    (r) => r.url().includes("/api/collection") && r.method() === "PUT",
    { timeout: 10_000 },
  );
  await page.locator("#btn-settings").click();
  await page.locator("#settings-collection").fill("1 Sol Ring\n1 Arcane Signet\nLightning Bolt\n");
  await page.locator("#settings-save").click();
  // Now let the delayed refresh land -- before the fix this blanked the box.
  releaseGet();
  const put = await putSeen;
  expect(put.postDataJSON().text).toContain("Arcane Signet");
  await expect(page.locator("#settings-collection-state")).toHaveText(/3 cards/);
  await expect(page.locator("#settings-collection")).toHaveValue("");
  await expect(page.locator("#settings-dialog")).toBeHidden({ timeout: 5_000 });
});

test("refreshing the collection state never blanks text the user has typed", async ({ page }) => {
  await gotoApp(page);
  const firstGet = page.waitForResponse((r) => r.url().includes("/api/collection") && r.request().method() === "GET");
  await page.locator("#btn-settings").click();
  await firstGet;
  await page.locator("#settings-collection").fill("1 Sol Ring\n");
  // A second refresh (what opening/closing or a clear-state call does)
  await page.evaluate(() => fetch("/api/collection").then(() => {}));
  await page.waitForTimeout(300);
  await expect(page.locator("#settings-collection")).toHaveValue("1 Sol Ring\n");
  await page.locator("#settings-cancel").click();
});

// Round 5 (2027-01-01): an abandoned paste must not be imported later.
// Closing never cleared the box, so Cancel (or Escape) left the text in
// place and the NEXT Save - made for something else entirely - replaced
// the whole registered collection with it.
for (const how of ["Cancel", "Escape"]) {
  test(`a collection paste abandoned with ${how} is gone on reopen and is not imported by a later Save`, async ({ page }) => {
    await gotoApp(page);
    let collectionPuts = 0;
    page.on("request", (r) => {
      if (r.url().includes("/api/collection") && r.method() === "PUT") collectionPuts += 1;
    });
    await page.locator("#btn-settings").click();
    await expect(page.locator("#settings-status")).toHaveText("");
    await page.locator("#settings-collection").fill("1 Sol Ring\n1 Arcane Signet\n");
    if (how === "Cancel") await page.locator("#settings-cancel").click();
    else await page.keyboard.press("Escape");
    await expect(page.locator("#settings-dialog")).toBeHidden();

    await page.locator("#btn-settings").click();
    await expect(page.locator("#settings-status")).toHaveText("");
    await expect(page.locator("#settings-collection")).toHaveValue("");
    const put = page.waitForResponse(
      (r) => r.url().includes("/api/config") && r.request().method() === "PUT",
    );
    await page.locator("#settings-save").click();
    expect((await put).status()).toBe(200);
    await expect(page.locator("#settings-dialog")).toBeHidden({ timeout: 5_000 });
    expect(collectionPuts).toBe(0);
  });
}

// Web-backend contract of this round: GET /api/config may carry
// `config_error`, a sentence to show.
test("a config_error from the server is shown in the Settings status line", async ({ page }) => {
  await gotoApp(page);
  await page.route("**/api/config", async (route) => {
    if (route.request().method() !== "GET") {
      await route.continue();
      return;
    }
    const real = await route.fetch();
    const body = await real.json();
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        ...body,
        config_error: "config.json could not be read; showing defaults",
      }),
    });
  });
  await page.locator("#btn-settings").click();
  await expect(page.locator("#settings-status")).toHaveText(
    "config.json could not be read; showing defaults",
  );
  await page.locator("#settings-cancel").click();
});

// 2027-01-01: the "Moxfield user" setting was removed. Saving the
// dialog must not send the key any more.
test("the settings dialog has no Moxfield user field and does not send the key", async ({ page }) => {
  await gotoApp(page);
  await page.locator("#btn-settings").click();
  await expect(page.locator("#settings-dialog")).toBeVisible();
  await expect(page.locator("#settings-moxfield")).toHaveCount(0);
  await expect(page.locator("#settings-dialog")).not.toContainText("Moxfield user");
  await expect(page.locator("#settings-status")).not.toHaveText(/loading/);

  const put = page.waitForRequest(
    (r) => r.url().includes("/api/config") && r.method() === "PUT",
  );
  await page.locator("#settings-save").click();
  const sent = (await put).postDataJSON();
  expect(Object.keys(sent)).not.toContain("moxfield_user");
  await expect(page.locator("#settings-dialog")).toBeHidden({ timeout: 5_000 });
});
