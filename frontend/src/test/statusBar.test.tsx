import { fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { MenuStatusStrip, StatusBar } from '../components/StatusBar';
import type { HealthStatus } from '../types';

const baseHealth: HealthStatus = {
  status: 'degraded',
  radio_connected: false,
  radio_initializing: false,
  connection_info: null,
  database_size_mb: 1.2,
  oldest_undecrypted_timestamp: null,
  fanout_statuses: {},
  bots_disabled: false,
};

describe('StatusBar', () => {
  it('shows Radio Initializing while setup is still running', () => {
    render(
      <StatusBar
        health={{ ...baseHealth, radio_connected: true, radio_initializing: true }}
        config={null}
        onSettingsClick={vi.fn()}
      />
    );

    expect(screen.getByRole('status', { name: 'Radio Initializing' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Reconnect' })).not.toBeInTheDocument();
  });

  it('shows Radio OK when the radio is connected and ready', () => {
    render(
      <StatusBar
        health={{ ...baseHealth, status: 'ok', radio_connected: true }}
        config={null}
        onSettingsClick={vi.fn()}
      />
    );

    expect(screen.getByRole('status', { name: 'Radio OK' })).toBeInTheDocument();
  });

  it('shows Radio Disconnected when the radio is unavailable', () => {
    render(<StatusBar health={baseHealth} config={null} onSettingsClick={vi.fn()} />);

    expect(screen.getByRole('status', { name: 'Radio Disconnected' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Reconnect' })).toBeInTheDocument();
  });

  it('shows Radio Paused and a Connect action when reconnect attempts are paused', () => {
    render(
      <StatusBar
        health={{ ...baseHealth, radio_state: 'paused' }}
        config={null}
        onSettingsClick={vi.fn()}
      />
    );

    expect(screen.getByRole('status', { name: 'Radio Paused' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Connect' })).toBeInTheDocument();
  });

  it('shows the status words on every screen size, as a 44px link to Network', () => {
    const onStatusClick = vi.fn();
    render(
      <StatusBar
        health={{ ...baseHealth, status: 'ok', radio_connected: true }}
        config={null}
        onSettingsClick={vi.fn()}
        onStatusClick={onStatusClick}
      />
    );
    const words = screen.getByText('Radio OK');
    // Not tucked away below lg any more; 12px.
    expect(words.className).not.toMatch(/hidden/);
    expect(words.className).toContain('text-xs');
    const link = screen.getByRole('link', { name: 'Radio OK' });
    expect(link).toHaveAttribute('href', '#othex/network');
    expect(link.className).toContain('min-h-[44px]');
    expect(link).toContainElement(screen.getByRole('status', { name: 'Radio OK' }));
    fireEvent.click(link);
    expect(onStatusClick).toHaveBeenCalledTimes(1);
  });

  it('gives the word mark way on narrow screens when the status needs the room', () => {
    const { unmount } = render(
      <StatusBar
        health={{ ...baseHealth, status: 'ok', radio_connected: true }}
        config={null}
        onSettingsClick={vi.fn()}
      />
    );
    expect(screen.getByText('Othex Mesh').className).not.toContain('max-[399px]:hidden');
    unmount();
    render(<StatusBar health={baseHealth} config={null} onSettingsClick={vi.fn()} />);
    expect(screen.getByText('Othex Mesh').className).toContain('max-[399px]:hidden');
    expect(screen.getByText('Radio Disconnected')).toBeInTheDocument();
  });

  it('in Settings, phones get a 44px back control top left', () => {
    const onSettingsClick = vi.fn();
    render(
      <StatusBar health={baseHealth} config={null} settingsMode onSettingsClick={onSettingsClick} />
    );
    const back = screen.getByRole('button', { name: 'Close settings' });
    expect(back.className).toContain('md:hidden');
    expect(back.className).toContain('h-11');
    expect(back.parentElement?.firstElementChild).toBe(back);
    fireEvent.click(back);
    expect(onSettingsClick).toHaveBeenCalledTimes(1);
    // The top-bar Back to Chat stays for larger screens.
    expect(screen.getByRole('button', { name: 'Back to Chat' })).toBeInTheDocument();
  });

  it('toggles between Othex dark and Othex light from the shortcut button', () => {
    localStorage.setItem('remoteterm-theme', 'cyberpunk');

    render(<StatusBar health={baseHealth} config={null} onSettingsClick={vi.fn()} />);

    const themeToggle = screen.getByRole('button', { name: 'Switch to Othex light' });
    fireEvent.click(themeToggle);

    expect(localStorage.getItem('remoteterm-theme')).toBe('othex-light');
    expect(document.documentElement.dataset.theme).toBe('othex-light');

    fireEvent.click(screen.getByRole('button', { name: 'Switch to Othex dark' }));

    expect(localStorage.getItem('remoteterm-theme')).toBe('othex'); // Othex: dark = Othex theme
    expect(document.documentElement.dataset.theme).toBe('othex');
  });

  describe('with Follow OS theme saved', () => {
    const originalMatchMedia = globalThis.matchMedia;

    afterEach(() => {
      globalThis.matchMedia = originalMatchMedia;
    });

    // Stub matchMedia so prefers-color-scheme: light returns the desired value.
    const setPrefersLight = (isLight: boolean) => {
      Object.defineProperty(globalThis, 'matchMedia', {
        configurable: true,
        value: (query: string) => ({
          matches: query.includes('light') ? isLight : !isLight,
          media: query,
          onchange: null,
          addListener: () => {},
          removeListener: () => {},
          addEventListener: () => {},
          removeEventListener: () => {},
          dispatchEvent: () => false,
        }),
      });
    };

    it('clicking toggle while OS prefers dark overrides follow-os into explicit light', () => {
      setPrefersLight(false);
      localStorage.setItem('remoteterm-theme', 'follow-os');

      render(<StatusBar health={baseHealth} config={null} onSettingsClick={vi.fn()} />);

      // OS is dark → effective is othex → toggle offers "Switch to Othex light"
      const toggle = screen.getByRole('button', { name: 'Switch to Othex light' });
      fireEvent.click(toggle);

      expect(localStorage.getItem('remoteterm-theme')).toBe('othex-light');
      expect(document.documentElement.dataset.theme).toBe('othex-light');
    });

    it('clicking toggle while OS prefers light overrides follow-os into explicit dark', () => {
      setPrefersLight(true);
      localStorage.setItem('remoteterm-theme', 'follow-os');

      render(<StatusBar health={baseHealth} config={null} onSettingsClick={vi.fn()} />);

      // OS is light → effective is othex-light → toggle offers "Switch to Othex dark"
      const toggle = screen.getByRole('button', { name: 'Switch to Othex dark' });
      fireEvent.click(toggle);

      expect(localStorage.getItem('remoteterm-theme')).toBe('othex'); // Othex: dark = Othex theme
      expect(document.documentElement.dataset.theme).toBe('othex');
    });
  });
});

describe('MenuStatusStrip (the small-screen menu)', () => {
  afterEach(() => localStorage.removeItem('remoteterm-theme'));

  it('shows what the narrow header leaves out: status, radio, Settings, theme', () => {
    const onSettingsClick = vi.fn();
    render(
      <MenuStatusStrip
        health={{ ...baseHealth, status: 'ok', radio_connected: true }}
        config={{ name: 'Ridge Base', public_key: 'AB'.repeat(32) } as never}
        onSettingsClick={onSettingsClick}
      />
    );
    const strip = screen.getByTestId('menu-status');
    expect(strip.textContent).toMatch(/Radio OK/);
    expect(strip.textContent).toMatch(/Ridge Base/);
    expect(screen.getByRole('button', { name: 'Copy public key' }).textContent).toBe('abababab…');
    fireEvent.click(screen.getByRole('button', { name: 'Settings' }));
    expect(onSettingsClick).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByRole('button', { name: /^Switch to Othex/ }));
    expect(localStorage.getItem('remoteterm-theme')).toMatch(/^othex/);
    for (const b of screen.getAllByRole('button')) expect(b.className).toMatch(/min-h-\[44px\]/);
  });

  it('has a 44px close button top right, beside the status and radio name', () => {
    const onClose = vi.fn();
    render(
      <MenuStatusStrip
        health={{ ...baseHealth, status: 'ok', radio_connected: true }}
        config={{ name: 'Ridge Base', public_key: 'AB'.repeat(32) } as never}
        onSettingsClick={vi.fn()}
        onClose={onClose}
      />
    );
    const close = screen.getByRole('button', { name: 'Close menu' });
    expect(close.className).toMatch(/h-11/);
    expect(close.className).toMatch(/w-11/);
    // First row: status and name, then the close button; key, Settings and theme stay below.
    const firstRow = close.parentElement!;
    expect(firstRow.textContent).toMatch(/Radio OK/);
    expect(firstRow.textContent).toMatch(/Ridge Base/);
    expect(firstRow.lastElementChild).toBe(close);
    expect(firstRow).not.toContainElement(screen.getByRole('button', { name: 'Settings' }));
    fireEvent.click(close);
    expect(onClose).toHaveBeenCalledTimes(1);
  });
});
