import { test, expect, nudgeEchoBot } from "../helpers/meshTrafficTest";

test.describe("Packet Feed page", () => {
  test("packet feed page loads and shows header", async ({ page }) => {
    await page.goto("/#raw");

    await expect(
      page.getByRole("heading", { name: "Packets", exact: true }),
    ).toBeVisible({ timeout: 10_000 });
  });

  test("a wide screen shows the filters and no Show Filters button", async ({
    page,
  }) => {
    await page.setViewportSize({ width: 1280, height: 720 });
    await page.goto("/#raw");
    await expect(
      page.getByRole("heading", { name: "Packets", exact: true }),
    ).toBeVisible({ timeout: 10_000 });

    // The filter panel sits beside the feed; the phone copy stays hidden.
    const hexFilter = page
      .getByLabel("Filter loaded packets by hex substring")
      .filter({ visible: true });
    await expect(hexFilter).toHaveCount(1);
    await expect(hexFilter).toBeVisible();
    await expect(
      page.getByRole("button", { name: "Show Filters" }),
    ).toBeHidden();
  });

  test(
    "a packet appears in the raw packet feed",
    { tag: "@mesh-traffic" },
    async ({ page }) => {
      // This test waits for real RF traffic — needs 180s timeout
      test.setTimeout(180_000);

      await page.goto("/#raw");
      await expect(
        page.getByRole("heading", { name: "Packets", exact: true }),
      ).toBeVisible({ timeout: 10_000 });

      // Nudge the echo bot once the feed is open: it may answer within a second
      await nudgeEchoBot();

      // Wait for any route-type badge to appear, confirming a packet rendered
      const routeBadge = page.locator(
        '[title="Flood"], [title="Direct"], [title="Transport Flood"], [title="Transport Direct"]',
      );
      await expect(routeBadge.first()).toBeVisible({ timeout: 170_000 });
    },
  );
});
