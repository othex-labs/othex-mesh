import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';

import {
  OthexMobileNav,
  OthexSidebarNav,
  SIDEBAR_SECTIONS_OPEN_KEY,
  type OthexShell,
} from '../nav';
import { resetOthexNavForTests } from '../navStore';
import { resetSessionStateForTests } from '../session';

const assign = vi.fn();
const originalLocation = window.location;

function shell(): OthexShell {
  return {
    sidebarProps: { onSelectConversation: vi.fn(), channels: [], contacts: [] },
    statusProps: { health: null, config: null },
    settingsProps: {},
    showSettings: false,
    onToggleSettingsView: vi.fn(),
    onCloseSettingsView: vi.fn(),
    onSidebarOpenChange: vi.fn(),
    activeConversation: null,
  } as unknown as OthexShell;
}

function serverWithLogin(login: boolean) {
  const f = vi.fn(async (url: string) => {
    if (url === './api/othex/session') {
      return { ok: true, status: 200, json: async () => ({ login }) } as Response;
    }
    return { ok: true, status: 200, json: async () => ({ ok: true }) } as Response;
  });
  vi.stubGlobal('fetch', f);
  return f;
}

beforeEach(() => {
  localStorage.setItem(SIDEBAR_SECTIONS_OPEN_KEY, '1'); // desktop list open
  resetOthexNavForTests();
  resetSessionStateForTests();
  assign.mockReset();
  Object.defineProperty(window, 'location', {
    configurable: true,
    value: { ...originalLocation, pathname: '/', search: '', hash: '#othex/map', assign },
  });
});

afterEach(() => {
  localStorage.removeItem(SIDEBAR_SECTIONS_OPEN_KEY);
  vi.unstubAllGlobals();
  Object.defineProperty(window, 'location', { configurable: true, value: originalLocation });
  resetOthexNavForTests();
});

describe('Othex sign out', () => {
  it('desktop: signs out on the server, then opens the login page', async () => {
    const f = serverWithLogin(true);
    render(<OthexSidebarNav activeConversation={null} />);
    const button = await screen.findByRole('button', { name: 'Sign out' });
    expect(button.className).not.toMatch(/font-(bold|semibold|medium)/);
    fireEvent.click(button);
    await waitFor(() => expect(assign).toHaveBeenCalledOnce());
    expect(f).toHaveBeenCalledWith(
      './api/othex/logout',
      expect.objectContaining({ method: 'POST' })
    );
    expect(assign).toHaveBeenCalledWith('./othex/login?next=%2F%23othex%2Fmap');
  });

  it('mobile: Sign out sits under More', async () => {
    serverWithLogin(true);
    render(<OthexMobileNav shell={shell()} route={null} />);
    fireEvent.click(screen.getByRole('button', { name: 'More' }));
    const sheet = await screen.findByRole('dialog');
    fireEvent.click(await within(sheet).findByRole('button', { name: 'Sign out' }));
    await waitFor(() => expect(assign).toHaveBeenCalledOnce());
  });

  it('is hidden when password login is off', async () => {
    const f = serverWithLogin(false);
    render(<OthexSidebarNav activeConversation={null} />);
    await waitFor(() => expect(f).toHaveBeenCalled());
    await Promise.resolve();
    expect(screen.queryByRole('button', { name: 'Sign out' })).toBeNull();
  });
});
