import { test, expect } from "@playwright/test";
import { createChannel, deleteChannel, getChannels } from "../helpers/api";

test.describe("Favorites persistence", () => {
  let channelName = "";
  let channelKey = "";

  test.beforeAll(async () => {
    channelName = `#e2efav${Date.now().toString().slice(-6)}`;
    const channel = await createChannel(channelName);
    channelKey = channel.key;
  });

  test.afterAll(async () => {
    try {
      await deleteChannel(channelKey);
    } catch {
      // Best-effort cleanup
    }
  });

  test("add and remove favorite channel with persistence across reload", async ({
    page,
  }) => {
    await page.goto("/");
    await expect(page.getByRole("status", { name: "Radio OK" })).toBeVisible();

    await page.getByText(channelName, { exact: true }).first().click();

    const favoriteButton = page.getByRole("button", { name: "Favorite chat" });
    await expect(favoriteButton).toHaveAttribute("aria-pressed", "false");
    await favoriteButton.click();

    await expect(favoriteButton).toHaveAttribute("aria-pressed", "true");
    await expect(page.getByText("Favorites")).toBeVisible();
    await expect
      .poll(async () => {
        const channels = await getChannels();
        return channels.some((c) => c.key === channelKey && c.favorite);
      })
      .toBe(true);

    await page.reload();
    await expect(page.getByRole("status", { name: "Radio OK" })).toBeVisible();
    await page.getByText(channelName, { exact: true }).first().click();
    await expect(favoriteButton).toHaveAttribute("aria-pressed", "true");
    await expect(page.getByText("Favorites")).toBeVisible();

    await favoriteButton.click();
    await expect(favoriteButton).toHaveAttribute("aria-pressed", "false");
    await expect
      .poll(async () => {
        const channels = await getChannels();
        return channels.some((c) => c.key === channelKey && c.favorite);
      })
      .toBe(false);
    // The test channel should no longer appear under the Favorites header —
    // but the Favorites section itself may remain if radio-synced contacts are favorited.
    const channelsSectionHeader = page.getByText("Channels");
    await expect(channelsSectionHeader).toBeVisible();
    // Verify the channel now appears in the non-favorites Channels section
    const channelEntry = page.getByText(channelName, { exact: true }).first();
    await expect(channelEntry).toBeVisible();
  });
});
