import { test, expect } from "@playwright/test";

test.describe("Health & UI basics", () => {
  test("page loads and shows connected status", async ({ page }) => {
    await page.goto("/");

    // Status bar shows the connected-ready label
    await expect(page.getByRole("status", { name: "Radio OK" })).toBeVisible();

    // Sidebar is visible with key sections (Tools use the short names since 1.2.0)
    const sidebar = page.getByRole("navigation", { name: "Conversations" });
    await expect(sidebar).toBeVisible();
    await sidebar.getByRole("button", { name: "Tools", exact: true }).click();
    await expect(sidebar.getByText("Packets", { exact: true })).toBeVisible();
    await expect(sidebar.getByText("Map", { exact: true })).toBeVisible();
  });

  test("sidebar shows Channels and Contacts sections", async ({ page }) => {
    await page.goto("/");

    await expect(
      page.getByText("Channels", { exact: true }).first(),
    ).toBeVisible();
    await expect(
      page.getByText("Contacts", { exact: true }).first(),
    ).toBeVisible();
  });
});
