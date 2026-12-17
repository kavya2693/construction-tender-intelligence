import { expect, test, type Page } from "@playwright/test";

async function elevatorTender(page: Page): Promise<string> {
  const res = await page.request.get("/api/tenders");
  const tenders = (await res.json()) as { id: string; category: string }[];
  const t = tenders.find((x) => x.category === "elevators");
  if (!t) throw new Error("seed the elevator tender first: tender-intel seed");
  return t.id;
}

test("every view renders without console errors", async ({ page }) => {
  const errors: string[] = [];
  page.on("console", (m) => m.type() === "error" && errors.push(m.text()));
  page.on("pageerror", (e) => errors.push(e.message));
  const id = await elevatorTender(page);
  const views: [string, RegExp][] = [
    ["overview", /Recommendation for review|Provisional recommendation|No eligible bid/],
    ["documents", /Documents/],
    ["comparison", /Requirement/],
    ["costs", /Budget cap/],
    ["investigation", /Contract exceptions/],
    ["clarifications", /Clarifications/],
    ["scenarios", /Scenario/],
    ["approvals", /Approvals and exports/],
    ["evaluation", /Evaluation/],
  ];
  for (const [view, text] of views) {
    await page.goto(`/#/${id}/${view}`);
    await expect(page.locator("main")).toContainText(text);
  }
  await expect(page.getByText("Synthetic data", { exact: true })).toBeVisible();
  expect(errors).toEqual([]);
});

test("a citation opens the source document and Escape closes it", async ({ page }) => {
  const id = await elevatorTender(page);
  await page.goto(`/#/${id}/comparison`);
  await page.getByRole("button", { name: /, R-LOAD-P: / }).first().click();
  const cite = page.getByRole("button", { name: /^Open source:/ }).first();
  await cite.click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(dialog).toBeHidden();
  await expect(cite).toBeFocused();
});

test("budget-cut scenario explains why no bid is eligible", async ({ page }) => {
  const id = await elevatorTender(page);
  await page.goto(`/#/${id}/scenarios`);
  await page.getByRole("button", { name: /Budget AED 4,050,000/ }).click();
  await expect(page.locator("main")).toContainText("No eligible bid");
  await expect(page.locator("main")).toContainText(/what-if/i);
});

test("a read-only reviewer cannot start a run", async ({ page }) => {
  const id = await elevatorTender(page);
  await page.goto(`/#/${id}/investigation`);
  await page.getByLabel("Demo role").selectOption("sam.viewer");
  await expect(page.getByRole("button", { name: "Run analysis" })).toBeDisabled();
  await page.getByLabel("Demo role").selectOption("amira.buyer");
  await expect(page.getByRole("button", { name: "Run analysis" })).toBeEnabled();
});

test("a spreadsheet citation scrolls the cited cell into view", async ({ page }) => {
  const id = await elevatorTender(page);
  await page.goto(`/#/${id}/comparison`);
  await page.getByRole("button", { name: /, R-INSTALL-SCOPE: / }).first().click();
  await page.getByRole("button", { name: /^Open source: .*\.xlsx .*!/ }).first().click();
  await expect(page.locator("td.target")).toBeInViewport();
});
