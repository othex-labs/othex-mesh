import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';

import type { Conversation } from '../../types';
import {
  activeOthexNav,
  navigateOthex,
  openRadioControls,
  OTHEX_MOBILE_PRIMARY,
  OTHEX_NAV_GROUPS,
  OTHEX_NAV_ITEMS,
  OTHEX_TOOLS,
  OthexMobileNav,
  OthexSidebarNav,
  type OthexShell,
  SIDEBAR_SECTIONS_OPEN_KEY,
  useOthexShell,
} from '../nav';
import {
  getOthexRoute,
  installHistoryBridge,
  leaveOthexPage,
  openOthexPage,
  othexHash,
  parseOthexHash,
  resetOthexNavForTests,
} from '../navStore';

function fakeShell(overrides: Partial<OthexShell> = {}) {
  const onSelectConversation = vi.fn();
  const onToggleSettingsView = vi.fn();
  const onSidebarOpenChange = vi.fn();
  const onToggleCracker = vi.fn();
  const shell = {
    sidebarProps: {
      onSelectConversation,
      onToggleCracker,
      showCracker: false,
      crackerRunning: false,
      channels: [{ key: '8B3387E9C5CDEA6AC9E5EDBAA115CD72', name: 'Public' }],
      contacts: [],
    },
    statusProps: { health: null, config: null },
    settingsProps: {},
    showSettings: false,
    onToggleSettingsView,
    onCloseSettingsView: vi.fn(),
    onSidebarOpenChange,
    activeConversation: null,
    ...overrides,
  } as unknown as OthexShell;
  return {
    shell,
    onSelectConversation,
    onToggleSettingsView,
    onSidebarOpenChange,
    onToggleCracker,
  };
}

beforeEach(() => {
  resetOthexNavForTests();
  window.history.replaceState(null, '', '#');
  localStorage.removeItem(SIDEBAR_SECTIONS_OPEN_KEY);
});

/** The desktop sidebar list starts folded; open it. */
function openSections() {
  fireEvent.click(screen.getByRole('button', { name: /^Sections/ }));
}

afterEach(() => {
  resetOthexNavForTests();
});

describe('parseOthexHash', () => {
  it('reads Othex pages and ignores everything else', () => {
    expect(parseOthexHash('#othex/network')).toEqual({ page: 'network' });
    expect(parseOthexHash('othex/radio')).toEqual({ page: 'radio' });
    expect(parseOthexHash('#othex/node/abcdef')).toEqual({ page: 'node', arg: 'abcdef' });
    expect(parseOthexHash('#othex/node')).toEqual({ page: 'nodes' });
    expect(parseOthexHash('#othex/unknown')).toBeNull();
    expect(parseOthexHash('#channel/abc')).toBeNull();
    expect(parseOthexHash('#map')).toBeNull();
    expect(parseOthexHash('')).toBeNull();
  });

  it('survives bad escapes and round-trips args', () => {
    expect(parseOthexHash('#othex/node/%E0%A4%A')).toEqual({ page: 'nodes' });
    const route = { page: 'node' as const, arg: 'ab/cd ef' };
    expect(parseOthexHash(othexHash(route))).toEqual(route);
  });
});

describe('activeOthexNav', () => {
  const chan: Conversation = { type: 'channel', id: 'x', name: 'Public' };
  it('maps routes and conversations to nav items', () => {
    expect(activeOthexNav(null, chan, false)).toBe('chats');
    expect(activeOthexNav(null, { type: 'contact', id: 'k', name: 'Fern' }, false)).toBe('chats');
    expect(activeOthexNav(null, { type: 'map', id: 'map', name: 'Map' }, false)).toBe('map');
    expect(activeOthexNav(null, { type: 'raw', id: 'raw', name: 'Raw' }, false)).toBe('packets');
    expect(activeOthexNav({ page: 'node', arg: 'k' }, chan, false)).toBe('nodes');
    expect(activeOthexNav({ page: 'network' }, chan, false)).toBe('network');
    expect(activeOthexNav({ page: 'network' }, chan, true)).toBe('settings');
    expect(activeOthexNav(null, null, false)).toBeNull();
  });
});

describe('history bridge', () => {
  it('opens a page and keeps its hash against core replaces', () => {
    installHistoryBridge();
    act(() => openOthexPage({ page: 'network' }));
    expect(window.location.hash).toBe('#othex/network');
    expect(getOthexRoute()).toEqual({ page: 'network' });

    // The core app's startup/label fallback rewrites the hash to a chat.
    window.history.replaceState(null, '', '#channel/8B3387E9C5CDEA6AC9E5EDBAA115CD72/Public');
    expect(window.location.hash).toBe('#othex/network');
    expect(getOthexRoute()).toEqual({ page: 'network' });
  });

  it('closes the page when the user goes elsewhere', () => {
    installHistoryBridge();
    act(() => openOthexPage({ page: 'radio' }));
    window.history.pushState(null, '', '#raw');
    expect(getOthexRoute()).toBeNull();

    act(() => openOthexPage({ page: 'nodes' }));
    window.history.replaceState(null, '', '#settings/radio');
    expect(getOthexRoute()).toBeNull();
    expect(window.location.hash).toBe('#settings/radio');
  });

  it('follows a hash pushed by someone else and leaveOthexPage pushes the next hash', () => {
    installHistoryBridge();
    window.history.pushState(null, '', '#othex/node/feedc0de');
    expect(getOthexRoute()).toEqual({ page: 'node', arg: 'feedc0de' });
    act(() => leaveOthexPage('#map'));
    expect(getOthexRoute()).toBeNull();
    expect(window.location.hash).toBe('#map');
  });
});

describe('navigateOthex', () => {
  it('routes conversation-backed sections through the core app', () => {
    installHistoryBridge();
    const { shell, onSelectConversation } = fakeShell();
    act(() => navigateOthex('packets', shell));
    expect(onSelectConversation).toHaveBeenLastCalledWith({
      type: 'raw',
      id: 'raw',
      name: 'Raw Packet Feed',
    });
    act(() => navigateOthex('map', shell));
    expect(onSelectConversation).toHaveBeenLastCalledWith({
      type: 'map',
      id: 'map',
      name: 'Node Map',
    });
    act(() => navigateOthex('chats', shell));
    expect(onSelectConversation).toHaveBeenLastCalledWith({
      type: 'channel',
      id: '8B3387E9C5CDEA6AC9E5EDBAA115CD72',
      name: 'Public',
    });
  });

  it('opens Othex pages and settings', () => {
    installHistoryBridge();
    const { shell, onToggleSettingsView, onSidebarOpenChange } = fakeShell();
    act(() => navigateOthex('nodes', shell));
    expect(getOthexRoute()).toEqual({ page: 'nodes' });
    expect(onSidebarOpenChange).toHaveBeenCalledWith(false);
    act(() => navigateOthex('settings', shell));
    expect(getOthexRoute()).toBeNull();
    expect(onToggleSettingsView).toHaveBeenCalledTimes(1);
  });
});

describe('nav lists', () => {
  it('has every section in the brief, in order', () => {
    expect(OTHEX_NAV_ITEMS.map((i) => i.label)).toEqual([
      'Chats',
      'Map',
      'Packets',
      'Nodes',
      'Radio controls',
      'My radios',
      'Network',
      'Bot',
      'Settings',
      'Credits',
    ]);
    expect(OTHEX_MOBILE_PRIMARY).toEqual(['chats', 'map', 'packets', 'nodes']);
  });

  it('one ordered group list covers every section exactly once', () => {
    expect(OTHEX_NAV_GROUPS.map((g) => g.title)).toEqual([
      'Main',
      'Radio',
      'Look around',
      'Tools',
      'App',
    ]);
    const ids = OTHEX_NAV_GROUPS.flatMap((g) => g.ids);
    expect([...ids].sort()).toEqual(OTHEX_NAV_ITEMS.map((i) => i.id).sort());
    expect(new Set(ids).size).toBe(ids.length);
    expect(OTHEX_NAV_GROUPS[0].ids).toEqual(OTHEX_MOBILE_PRIMARY);
    expect(OTHEX_TOOLS.map((t) => t.label)).toEqual([
      'Mesh visualizer',
      'Trace',
      'Message Search',
      'Channel Finder',
      'Recently deleted',
    ]);
  });

  it('sidebar lists the sections in the same groups and order as More', () => {
    render(<OthexSidebarNav activeConversation={null} />);
    openSections();
    const all = screen.getByRole('group', { name: 'Othex sections' });
    const labels = within(all)
      .getAllByRole('button')
      .slice(1)
      .map((b) => b.getAttribute('aria-label') ?? b.textContent);
    expect(labels).toEqual([
      'Chats',
      'Map',
      'Packets',
      'Nodes',
      'Radio controls',
      'My radios',
      'Network',
      'Bot',
      'Settings',
      'Credits',
    ]);
    const look = screen.getByRole('group', { name: 'Look around' });
    expect(
      within(look)
        .getAllByRole('button')
        .map((b) => b.textContent)
    ).toEqual(['Network', 'Bot']);
    const app = screen.getByRole('group', { name: 'App' });
    expect(
      within(app)
        .getAllByRole('button')
        .map((b) => b.textContent)
    ).toEqual(['Settings', 'Credits']);
  });

  it('sidebar starts folded to one row that names the current section, and remembers when opened', () => {
    const { unmount } = render(
      <OthexSidebarNav activeConversation={{ type: 'raw', id: 'raw', name: 'Raw' }} />
    );
    const toggle = screen.getByRole('button', { name: /^Sections/ });
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    expect(screen.getByTestId('sections-current').textContent).toBe('Packets');
    expect(screen.queryByRole('button', { name: 'Network' })).toBeNull();
    fireEvent.click(toggle);
    expect(toggle).toHaveAttribute('aria-expanded', 'true');
    expect(screen.getByRole('button', { name: 'Network' })).toBeInTheDocument();
    expect(localStorage.getItem(SIDEBAR_SECTIONS_OPEN_KEY)).toBe('1');
    unmount();
    render(<OthexSidebarNav activeConversation={null} />);
    expect(screen.getByRole('button', { name: /^Sections/ })).toHaveAttribute(
      'aria-expanded',
      'true'
    );
    fireEvent.click(screen.getByRole('button', { name: /^Sections/ }));
    expect(localStorage.getItem(SIDEBAR_SECTIONS_OPEN_KEY)).toBe('0');
  });

  it('sidebar shows all ten sections and marks the active one', () => {
    render(<OthexSidebarNav activeConversation={{ type: 'raw', id: 'raw', name: 'Raw' }} />);
    openSections();
    const group = screen.getByRole('group', { name: 'Othex sections' });
    // Ten sections plus the Sections toggle.
    expect(within(group).getAllByRole('button')).toHaveLength(11);
    expect(within(group).getByRole('button', { name: 'Packets' })).toHaveAttribute(
      'aria-current',
      'page'
    );
  });

  it('mobile nav shows four tabs plus More, and More opens the rest', () => {
    installHistoryBridge();
    const { shell } = fakeShell({
      activeConversation: { type: 'map', id: 'map', name: 'Node Map' },
    });
    render(<OthexMobileNav shell={shell} route={null} />);
    const nav = screen.getByTestId('othex-mobile-nav');
    expect(nav).toHaveClass('md:hidden');
    const tabs = within(nav).getAllByRole('button');
    expect(tabs.map((b) => b.textContent)).toEqual(['Chats', 'Map', 'Packets', 'Nodes', 'More']);
    expect(within(nav).getByRole('button', { name: 'Map' })).toHaveAttribute(
      'aria-current',
      'page'
    );

    fireEvent.click(within(nav).getByRole('button', { name: 'More' }));
    const sheet = screen.getByRole('dialog');
    for (const label of ['Network', 'Radio controls', 'My radios', 'Bot', 'Settings', 'Credits']) {
      expect(within(sheet).getByRole('button', { name: label })).toBeInTheDocument();
    }
    fireEvent.click(within(sheet).getByRole('button', { name: 'Network' }));
    expect(getOthexRoute()).toEqual({ page: 'network' });
  });

  it('a page opened from More takes over the sheet entry: one Back returns to Chats, no copy behind it', async () => {
    // A small model of the browser history (jsdom's back() is not synchronous).
    const h = window.history;
    const realReplace = h.replaceState.bind(h);
    const chats = '#channel/8B3387E9C5CDEA6AC9E5EDBAA115CD72/Public';
    realReplace(null, '', chats);
    const entries: { state: unknown; hash: string }[] = [{ state: null, hash: chats }];
    let at = 0;
    h.pushState = (state: unknown, _u: string, url?: string | URL | null) => {
      realReplace(state, '', url);
      entries.splice(at + 1, entries.length, { state, hash: window.location.hash });
      at += 1;
    };
    h.replaceState = (state: unknown, _u: string, url?: string | URL | null) => {
      realReplace(state, '', url);
      entries[at] = { state, hash: window.location.hash };
    };
    h.back = () => {
      if (at === 0) return;
      at -= 1;
      realReplace(entries[at].state, '', entries[at].hash);
      window.dispatchEvent(new PopStateEvent('popstate', { state: entries[at].state }));
    };
    try {
      installHistoryBridge();
      const { shell } = fakeShell({
        activeConversation: {
          type: 'channel',
          id: '8B3387E9C5CDEA6AC9E5EDBAA115CD72',
          name: 'Public',
        },
      });
      render(<OthexMobileNav shell={shell} route={null} />);
      fireEvent.click(screen.getByRole('button', { name: 'More' }));
      expect(entries).toHaveLength(2); // the sheet's own entry: Back closes it
      fireEvent.click(
        within(screen.getByRole('dialog')).getByRole('button', { name: 'Radio controls' })
      );
      expect(getOthexRoute()).toEqual({ page: 'radio' });
      // Let the sheet close and its release timer run.
      await act(async () => {
        await new Promise((r) => setTimeout(r, 450));
      });
      expect(entries.map((e) => e.hash)).toEqual([chats, '#othex/radio']);
      expect(at).toBe(1);

      act(() => h.back());
      expect(window.location.hash).toBe(chats);
      expect(getOthexRoute()).toBeNull();
      expect(at).toBe(0); // nothing left behind: a second Back leaves the app, not Chats again
    } finally {
      resetOthexNavForTests();
      delete (h as unknown as Record<string, unknown>).pushState;
      delete (h as unknown as Record<string, unknown>).replaceState;
      delete (h as unknown as Record<string, unknown>).back;
    }
  });

  it('marks the active tab with a bar, not color alone', () => {
    installHistoryBridge();
    const { shell } = fakeShell({
      activeConversation: { type: 'map', id: 'map', name: 'Node Map' },
    });
    render(<OthexMobileNav shell={shell} route={null} />);
    const nav = screen.getByTestId('othex-mobile-nav');
    const bars = within(nav).getAllByTestId('tab-indicator');
    expect(bars).toHaveLength(1);
    expect(within(nav).getByRole('button', { name: 'Map' })).toContainElement(bars[0]);
  });

  it('More sheet groups destinations, shows a status line and no install row without an offer', () => {
    installHistoryBridge();
    const { shell } = fakeShell();
    render(<OthexMobileNav shell={shell} route={null} />);
    fireEvent.click(screen.getByRole('button', { name: 'More' }));
    const sheet = screen.getByRole('dialog');
    expect(
      within(sheet)
        .getAllByRole('region')
        .map((r) => r.getAttribute('aria-label'))
    ).toEqual(['Radio', 'Look around', 'Tools', 'App']);
    expect(within(sheet).getByTestId('more-status').textContent).toMatch(/Server/);
    expect(within(sheet).queryByRole('button', { name: 'Install app' })).toBeNull();
  });

  it('More carries every sidebar tool in two columns of 48px rows, short names that fit 320 px', () => {
    installHistoryBridge();
    const { shell, onSelectConversation, onToggleCracker } = fakeShell();
    render(<OthexMobileNav shell={shell} route={null} />);
    fireEvent.click(screen.getByRole('button', { name: 'More' }));
    const tools = within(screen.getByRole('dialog')).getByRole('region', { name: 'Tools' });
    const grid = tools.querySelector('.grid');
    expect(grid?.className).toContain('grid-cols-2');
    expect(grid?.className).toContain('gap-2');
    const buttons = within(tools).getAllByRole('button');
    // "Mesh visua…", "Message S…" were cut off at 320 px: More shows one word each,
    // and the full name stays the button's name (it contains the word shown).
    expect(buttons.map((b) => b.textContent)).toEqual([
      'Visualizer',
      'Trace',
      'Search',
      'Finder',
      'Deleted',
    ]);
    const names = buttons.map((b) => b.getAttribute('aria-label') ?? b.textContent ?? '');
    expect(names).toEqual(OTHEX_TOOLS.map((t) => t.label));
    buttons.forEach((b, i) =>
      expect(names[i].toLowerCase()).toContain((b.textContent ?? '').toLowerCase())
    );
    for (const b of buttons) expect((b.textContent ?? '').length).toBeLessThanOrEqual(10);
    for (const b of buttons) expect(b.className).toMatch(/min-h-\[48px\]/);
    expect(within(tools).getByRole('button', { name: 'Channel Finder' })).toHaveAttribute(
      'aria-pressed',
      'false'
    );

    fireEvent.click(within(tools).getByRole('button', { name: 'Trace' }));
    expect(onSelectConversation).toHaveBeenLastCalledWith({
      type: 'trace',
      id: 'trace',
      name: 'Trace',
    });
    expect(window.location.hash).toBe('#trace');

    fireEvent.click(screen.getByRole('button', { name: 'More' }));
    fireEvent.click(
      within(screen.getByRole('dialog')).getByRole('button', { name: 'Channel Finder' })
    );
    expect(onToggleCracker).toHaveBeenCalledTimes(1);
  });

  it('Recently deleted opens over More, like it does over the sidebar', async () => {
    installHistoryBridge();
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => ({ ok: true, status: 200, json: async () => ({ items: [], now: 0 }) }))
    );
    try {
      const { shell } = fakeShell();
      render(<OthexMobileNav shell={shell} route={null} />);
      fireEvent.click(screen.getByRole('button', { name: 'More' }));
      fireEvent.click(screen.getByRole('button', { name: 'Recently deleted' }));
      expect(await screen.findByRole('heading', { name: 'Recently deleted' })).toBeInTheDocument();
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it('the More tab lights up while a tool from it is open', () => {
    installHistoryBridge();
    const { shell } = fakeShell({
      activeConversation: { type: 'visualizer', id: 'visualizer', name: 'Mesh Visualizer' },
    });
    render(<OthexMobileNav shell={shell} route={null} />);
    const nav = screen.getByTestId('othex-mobile-nav');
    expect(within(nav).getByRole('button', { name: 'More' })).toContainElement(
      within(nav).getByTestId('tab-indicator')
    );
  });

  it('the sidebar section grid shows on every screen size', () => {
    render(<OthexSidebarNav activeConversation={null} />);
    const group = screen.getByRole('group', { name: 'Othex sections' });
    expect(group).not.toHaveClass('hidden');
    expect(group.className).not.toMatch(/md:block/);
  });

  it('picking a section in the menu closes the menu sheet and opens the page', () => {
    installHistoryBridge();
    const { shell, onSidebarOpenChange } = fakeShell();
    function Harness() {
      useOthexShell(shell);
      return <OthexSidebarNav activeConversation={null} />;
    }
    render(<Harness />);
    openSections();
    fireEvent.click(screen.getByRole('button', { name: 'Network' }));
    expect(onSidebarOpenChange).toHaveBeenCalledWith(false);
    expect(getOthexRoute()).toEqual({ page: 'network' });
  });

  it('closes Settings before it opens the controls of a radio', async () => {
    installHistoryBridge();
    const closed: string[] = [];
    const { shell } = fakeShell({
      showSettings: true,
      onCloseSettingsView: () => {
        expect(getOthexRoute()).toBeNull(); // Settings would lie over the page
        closed.push('settings');
      },
    });
    function Harness() {
      useOthexShell(shell);
      return null;
    }
    render(<Harness />);
    act(() => openRadioControls(3));
    expect(closed).toEqual(['settings']);
    await waitFor(() => expect(getOthexRoute()).toEqual({ page: 'radio', arg: '3' }));
  });

  it('sidebar shows the radio pages under a Radio title with short labels that fit', () => {
    render(<OthexSidebarNav activeConversation={null} />);
    openSections();
    const radio = screen.getByRole('group', { name: 'Radio' });
    expect(within(radio).getByText('Radio')).toBeInTheDocument();
    const controls = within(radio).getByRole('button', { name: 'Radio controls' });
    const radios = within(radio).getByRole('button', { name: 'My radios' });
    expect(controls.textContent).toBe('Controls');
    expect(radios.textContent).toBe('Radios');
  });

  it('every nav button is at least 44px tall', () => {
    render(<OthexSidebarNav activeConversation={null} />);
    openSections();
    for (const b of screen.getAllByRole('button')) expect(b.className).toMatch(/min-h-\[44px\]/);
  });
});
