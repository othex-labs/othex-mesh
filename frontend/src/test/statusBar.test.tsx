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
});
