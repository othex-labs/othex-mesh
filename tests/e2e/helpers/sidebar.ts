import type { Locator, Page } from '@playwright/test';

type Section = 'Channels' | 'Contacts' | 'Repeaters' | 'Room Servers' | 'Tools';

export function sidebar(page: Page): Locator {
  return page.getByRole('navigation', { name: 'Conversations' });
}

/** The sidebar opens one section at a time; Channels is the one that is open at first. */
export async function openSection(page: Page, name: Section): Promise<void> {
  const header = sidebar(page).getByRole('button', { name, exact: true });
  if ((await header.getAttribute('aria-expanded')) !== 'true') await header.click();
}

export async function openContact(page: Page, name: string): Promise<void> {
  await openSection(page, 'Contacts');
  await sidebar(page).getByText(name, { exact: true }).first().click();
}

export async function openNewConversation(page: Page): Promise<Locator> {
  await sidebar(page).getByRole('button', { name: 'New conversation' }).click();
  return page.getByRole('dialog', { name: 'New conversation' });
}

export async function openMessageSearch(page: Page): Promise<Locator> {
  await sidebar(page).getByRole('button', { name: 'Search messages' }).click();
  return page.getByRole('main').getByRole('searchbox', { name: 'Search messages' });
}

/** The row of a message in the open chat (its text also shows as the preview in the sidebar). */
export function messageRow(page: Page, text: string): Locator {
  return page.locator('[data-message-id]').filter({ hasText: text });
}
