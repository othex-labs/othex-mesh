import { test, expect, type Page } from '@playwright/test';
import { getMainRadio, getRadioConfig, updateRadioConfig } from '../helpers/api';

/** Radio controls > Identity of this radio, where its name is. */
async function openIdentity(page: Page, radioId: number) {
  await page.goto(`/#othex/radio/${radioId}`);
  await page.getByRole('button', { name: /^Identity/ }).click();
  return page.locator('#othex-radio-name');
}

test.describe('Radio controls', () => {
  test('change the radio name and verify persistence', async ({ page }) => {
    const originalConfig = await getRadioConfig();
    const originalName = originalConfig.name;
    // The page's own links and picks may lead to another radio: this one, on both ways
    const radio = await getMainRadio();
    expect(originalConfig.public_key).toMatch(/^[0-9a-f]{64}$/i);
    expect(radio.pubkey).toBe(originalConfig.public_key);
    let mayHaveChanged = false;
    // A save that does not name this radio never leaves the browser
    await page.route(
      (url) => url.pathname.endsWith('/config'),
      async (route) => {
        const request = route.request();
        if (request.method() === 'PATCH') {
          const device = new URL(request.url()).searchParams.get('device');
          if (device !== originalConfig.public_key) return route.abort();
          mayHaveChanged = true;
        }
        await route.continue();
      }
    );

    // Use a randomized name per run to avoid collisions with stale state.
    const randomSuffix = Math.floor(Math.random() * 10000)
      .toString()
      .padStart(4, '0');
    const testName = `E2E${randomSuffix}`;

    try {
      await page.goto('/');
      await expect(page.getByRole('status', { name: 'Radio OK' })).toBeVisible();

      // --- Step 1: Change the name in Radio controls ---
      const nameInput = await openIdentity(page, radio.id);
      await expect(nameInput).toHaveValue(originalName);
      await nameInput.fill(testName);

      // Every change asks first; a new name applies without a reboot
      await page.getByRole('button', { name: 'Save', exact: true }).click();
      await page.getByRole('button', { name: 'Write settings', exact: true }).click();
      await expect(page.getByText('Saved.', { exact: true })).toBeVisible({ timeout: 10_000 });

      // --- Step 2: Verify via API (send_appstart refreshes cached info) ---
      const config = await getRadioConfig();
      expect(config).toMatchObject({ name: testName, public_key: originalConfig.public_key });

      // --- Step 3: Verify persistence across page reload ---
      await page.reload();
      await expect(page.getByRole('status', { name: 'Radio OK' })).toBeVisible({
        timeout: 15_000,
      });

      await expect(await openIdentity(page, radio.id)).toHaveValue(testName, { timeout: 10_000 });
    } finally {
      // Put the name back also when an assertion failed: only on the radio that had it, and
      // a radio left with the test's name fails the test.
      if (mayHaveChanged) {
        await updateRadioConfig({ name: originalName }, originalConfig.public_key);
        expect((await getRadioConfig()).name).toBe(originalName);
      }
    }
  });
});
