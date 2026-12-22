import { afterEach, describe, expect, it, vi } from 'vitest';
import { render, renderHook, screen, within } from '@testing-library/react';

import { COMPACT_LANDSCAPE_QUERY, isPhoneNav, PHONE_NAV_QUERY, usePhoneNav } from '../layout';
import { OthexMobileNav, type OthexShell } from '../nav';
import { StatusBar } from '../../components/StatusBar';
import { resetOthexNavForTests } from '../navStore';

const CL = '[@media(max-width:1023px)_and_(max-height:499px)]';
const original = window.matchMedia;

/** A tiny media query evaluator for one screen size. */
function screenSize(width: number, height: number) {
  const one = (q: string) =>
    q
      .split(' and ')
      .map((part) => part.trim().match(/^\((max|min)-(width|height):\s*(\d+)px\)$/))
      .every((m) => {
        if (!m) return false;
        const v = m[2] === 'width' ? width : height;
        return m[1] === 'max' ? v <= Number(m[3]) : v >= Number(m[3]);
      });
  Object.defineProperty(window, 'matchMedia', {
    configurable: true,
    writable: true,
    value: vi.fn((q: string) => ({
      matches: q.split(',').some((part) => one(part.trim())),
      media: q,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    })),
  });
}

afterEach(() => {
  Object.defineProperty(window, 'matchMedia', {
    configurable: true,
    writable: true,
    value: original,
  });
  resetOthexNavForTests();
});

describe('compact landscape', () => {
  it('uses the phone navigation below 768px and on short screens up to 1023px', () => {
    expect(PHONE_NAV_QUERY).toContain('(max-width: 767px)');
    expect(PHONE_NAV_QUERY).toContain(COMPACT_LANDSCAPE_QUERY);
    for (const [w, h, phone] of [
      [320, 568, true],
      [390, 844, true],
      [844, 390, true],
      [932, 430, true],
      [1023, 499, true],
      [1024, 499, false],
      [900, 500, false],
      [1280, 720, false],
      [768, 1024, false],
    ] as const) {
      screenSize(w, h);
      expect(isPhoneNav(), `${w}x${h}`).toBe(phone);
    }
    screenSize(844, 390);
    expect(renderHook(() => usePhoneNav()).result.current).toBe(true);
  });

  it('shows the menu button and the tab bar there, with 44px tabs on short screens', () => {
    render(
      <StatusBar health={null} config={null} onSettingsClick={vi.fn()} onMenuClick={vi.fn()} />
    );
    const menu = screen.getByRole('button', { name: 'Open menu' });
    expect(menu.className).toContain('md:hidden');
    expect(menu.className).toContain(`${CL}:inline-flex`);

    const shell = {
      sidebarProps: { onSelectConversation: vi.fn(), channels: [], contacts: [] },
      statusProps: { health: null, config: null },
      settingsProps: {},
      showSettings: false,
      onToggleSettingsView: vi.fn(),
      onCloseSettingsView: vi.fn(),
      onSidebarOpenChange: vi.fn(),
      activeConversation: null,
    } as unknown as OthexShell;
    render(<OthexMobileNav shell={shell} route={null} />);
    const nav = screen.getByTestId('othex-mobile-nav');
    expect(nav.className).toContain('md:hidden');
    expect(nav.className).toContain(`${CL}:flex`);
    for (const tab of within(nav).getAllByRole('button')) {
      expect(tab.className).toContain('[@media(max-height:499px)]:min-h-[44px]');
      expect(tab.className).toContain('[@media(max-height:499px)]:flex-row');
    }
  });
});
