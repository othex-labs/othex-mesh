import { test, expect } from '@playwright/test';
import { sidebar } from '../helpers/sidebar';
import { seedChannelUnread } from '../helpers/seed';

const CHANNEL_NAME = '#unread-e2e';

test.describe('Unread badge/pip', () => {
  test('unread badge appears for channel with new messages', async ({ page }) => {
    // Seed unread messages for the channel
    seedChannelUnread({ channelName: CHANNEL_NAME, unreadCount: 3 });

    await page.goto('/');
    await expect(page.getByRole('status', { name: 'Radio OK' })).toBeVisible();

    // The channel's row in the sidebar says how many messages are waiting
    await expect(
      sidebar(page).getByRole('button', { name: /^#unread-e2e .*3 unread messages/ })
    ).toBeVisible({ timeout: 15_000 });
  });
});
