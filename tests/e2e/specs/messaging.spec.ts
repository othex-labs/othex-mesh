import { test, expect } from '@playwright/test';
import { messageRow } from '../helpers/sidebar';
import { ensureTestChannel } from '../helpers/api';

const STATUS_BUTTON = /show delivery details/i;

test.describe('Channel messaging in #othex-e2e', () => {
  test.beforeEach(async () => {
    await ensureTestChannel();
  });

  test('send a message and see it appear', async ({ page }) => {
    await page.goto('/');

    // Click #othex-e2e in the sidebar (use exact match to avoid other names with it)
    await page.getByText('#othex-e2e', { exact: true }).first().click();

    // Verify conversation is open — the input placeholder includes the channel name
    await expect(page.getByPlaceholder(/message #othex-e2e/i)).toBeVisible();

    // Compose a unique message
    const testMessage = `e2e-test-${Date.now()}`;
    const input = page.getByPlaceholder(/type a message|message #othex-e2e/i);
    await input.fill(testMessage);

    // Send it
    await page.getByRole('button', { name: 'Send', exact: true }).click();

    // Verify message appears in the message list (use locator('span') to avoid
    // matching the textarea which may briefly retain the sent text)
    await expect(messageRow(page, testMessage)).toBeVisible({ timeout: 15_000 });
  });

  test('outgoing message shows ack indicator', async ({ page }) => {
    await page.goto('/');

    await page.getByText('#othex-e2e', { exact: true }).first().click();

    const testMessage = `ack-test-${Date.now()}`;
    const input = page.getByPlaceholder(/type a message|message #othex-e2e/i);
    await input.fill(testMessage);
    await page.getByRole('button', { name: 'Send', exact: true }).click();

    // Wait for the message to appear in the message list
    const messageEl = messageRow(page, testMessage);
    await expect(messageEl).toBeVisible({ timeout: 15_000 });

    // Under an outgoing message: not heard yet, or by how many repeaters. It opens the details.
    await expect(messageEl.getByRole('button', { name: STATUS_BUTTON })).toBeVisible();
  });

  test('resend outgoing channel message from message row', async ({ page }) => {
    await page.goto('/');

    await page.getByText('#othex-e2e', { exact: true }).first().click();
    await expect(page.getByPlaceholder(/message #othex-e2e/i)).toBeVisible();

    const testMessage = `resend-test-${Date.now()}`;
    const input = page.getByPlaceholder(/type a message|message #othex-e2e/i);
    await input.fill(testMessage);
    await page.getByRole('button', { name: 'Send', exact: true }).click();

    const messageEl = messageRow(page, testMessage).first();
    await expect(messageEl).toBeVisible({ timeout: 15_000 });

    // The resend choices are in the delivery details of the message
    await messageEl.getByRole('button', { name: STATUS_BUTTON }).click();

    const modal = page.getByRole('dialog');
    await expect(modal).toBeVisible({ timeout: 10_000 });

    // Byte-perfect resend option (within 30s) includes this helper text.
    const resendButton = modal.getByRole('button', {
      name: /Only new repeaters pass it on/i,
    });
    await expect(resendButton).toBeVisible({ timeout: 10_000 });

    const resendResponsePromise = page.waitForResponse(
      (response) =>
        response.request().method() === 'POST' &&
        /\/api\/othex\/radios\/send\/resend\/\d+/.test(response.url())
    );

    await resendButton.click();
    await page
      .getByRole('dialog', { name: 'Resend this message?' })
      .getByRole('button', { name: 'Resend', exact: true })
      .click();

    const resendResponse = await resendResponsePromise;
    expect(resendResponse.ok()).toBeTruthy();
    await expect(page.getByText('Message resent')).toBeVisible({ timeout: 10_000 });

    // Byte-perfect resend should not create a second visible row in this conversation.
    await expect(messageRow(page, testMessage)).toHaveCount(1);
  });
});
