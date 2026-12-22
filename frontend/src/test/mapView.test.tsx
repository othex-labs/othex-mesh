import { forwardRef } from 'react';
import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import {
  MapView,
  TILE_FAIL_AFTER,
  TILE_IDLE,
  defaultLayerIdForTheme,
  getSavedLayerId,
  tileStatusReducer,
} from '../components/MapView';
import type { Contact } from '../types';
import { QUALITY_COLORS } from '../othex/format';

const { leafletMap, nodesApi } = vi.hoisted(() => {
  const panes: Record<string, HTMLElement> = {};
  return {
    nodesApi: vi.fn((_days: number): Promise<unknown> => new Promise(() => {})),
    leafletMap: {
      setView: vi.fn(),
      fitBounds: vi.fn(),
      setMaxZoom: vi.fn(),
      setZoom: vi.fn(),
      getZoom: vi.fn(() => 2),
      invalidateSize: vi.fn(),
      getContainer: () => document.createElement('div'),
      getPane: (name: string) => panes[name],
      createPane: (name: string) => (panes[name] = document.createElement('div')),
    },
  };
});

// Othex: the links layer would fetch the graph; keep it pending in these tests.
vi.mock('../othex/networkApi', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../othex/networkApi')>();
  return {
    ...actual,
    othexApi: {
      ...actual.othexApi,
      graphHours: () => new Promise(() => {}),
      nodes: (days: number) => nodesApi(days),
    },
  };
});

vi.mock('react-leaflet', () => {
  const BaseLayer = ({
    children,
  }: {
    children: React.ReactNode;
    name: string;
    checked?: boolean;
  }) => <div>{children}</div>;
  const LayersControlMock = ({ children }: { children: React.ReactNode }) => <div>{children}</div>;
  (LayersControlMock as unknown as { BaseLayer: typeof BaseLayer }).BaseLayer = BaseLayer;
  return {
    MapContainer: ({ children }: { children: React.ReactNode }) => <div>{children}</div>,
    // Only the checked layer is on the map; it can report tile errors.
    TileLayer: ({
      url,
      className,
      eventHandlers,
    }: {
      url: string;
      className?: string;
      eventHandlers?: { tileerror?: () => void };
    }) => (
      <button
        type="button"
        data-testid="tile-layer"
        data-url={url}
        data-class={className}
        onClick={eventHandlers?.tileerror}
      >
        tile error
      </button>
    ),
    Tooltip: () => null,
    Marker: () => null,
    CircleMarker: forwardRef<
      HTMLDivElement,
      {
        children?: React.ReactNode;
        radius?: number;
        interactive?: boolean;
        pathOptions?: { fillColor?: string; fillOpacity?: number };
      }
    >(({ children, pathOptions, radius, interactive }, ref) => (
      <div
        ref={ref}
        data-testid={interactive === false ? 'marker-dot' : 'marker-hit'}
        data-radius={radius}
        data-fill-color={pathOptions?.fillColor}
        data-fill-opacity={pathOptions?.fillOpacity}
      >
        {children}
      </div>
    )),
    Popup: ({ children }: { children: React.ReactNode }) => <div>{children}</div>,
    Polyline: () => null,
    LayersControl: LayersControlMock,
    useMap: () => leafletMap,
    useMapEvents: () => null,
  };
});

describe('MapView', () => {
  it('renders a never-heard fallback for a focused contact without last_seen', () => {
    const contact: Contact = {
      public_key: 'aa'.repeat(32),
      name: 'Mystery Node',
      type: 1,
      flags: 0,
      direct_path: null,
      direct_path_len: -1,
      direct_path_hash_mode: -1,
      route_override_path: null,
      route_override_len: null,
      route_override_hash_mode: null,
      last_advert: null,
      lat: 40,
      lon: -74,
      last_seen: null,
      on_radio: false,
      favorite: false,
      last_contacted: null,
      last_read_at: null,
      first_seen: null,
    };

    render(<MapView contacts={[contact]} focusedKey={contact.public_key} />);

    expect(
      screen.getByText(/showing 1 contact heard in the last 7 days plus the focused contact/i)
    ).toBeInTheDocument();
    expect(screen.getByText('Last heard: Never heard by this server')).toBeInTheDocument();
  });

  it('invokes onSelectContact when the popup name is clicked', () => {
    const contact: Contact = {
      public_key: 'cc'.repeat(32),
      name: 'Clickable',
      type: 1,
      flags: 0,
      direct_path: null,
      direct_path_len: -1,
      direct_path_hash_mode: -1,
      route_override_path: null,
      route_override_len: null,
      route_override_hash_mode: null,
      last_advert: null,
      lat: 42,
      lon: -72,
      last_seen: Math.floor(Date.now() / 1000),
      on_radio: false,
      favorite: false,
      last_contacted: null,
      last_read_at: null,
      first_seen: null,
    };
    const onSelectContact = vi.fn();

    render(<MapView contacts={[contact]} onSelectContact={onSelectContact} />);

    const link = screen.getByRole('button', { name: 'Open chat' });
    expect(link).toHaveAttribute('title', 'Open conversation with Clickable');
    expect(screen.getByRole('button', { name: 'View node' })).toBeInTheDocument();
    fireEvent.click(link);

    expect(onSelectContact).toHaveBeenCalledWith(contact);
  });

  it('renders the popup name as plain text when no onSelectContact is provided', () => {
    const contact: Contact = {
      public_key: 'dd'.repeat(32),
      name: 'Static',
      type: 1,
      flags: 0,
      direct_path: null,
      direct_path_len: -1,
      direct_path_hash_mode: -1,
      route_override_path: null,
      route_override_len: null,
      route_override_hash_mode: null,
      last_advert: null,
      lat: 42,
      lon: -72,
      last_seen: Math.floor(Date.now() / 1000),
      on_radio: false,
      favorite: false,
      last_contacted: null,
      last_read_at: null,
      first_seen: null,
    };

    render(<MapView contacts={[contact]} />);

    expect(screen.queryByRole('button', { name: /open conversation with static/i })).toBeNull();
    expect(screen.getByText('Static')).toBeInTheDocument();
  });

  it('keeps the relative cutoff stable across re-renders that do not advance the clock', () => {
    vi.useFakeTimers();
    try {
      vi.setSystemTime(new Date('2026-03-15T12:00:00Z'));

      const contact: Contact = {
        public_key: 'bb'.repeat(32),
        name: 'Almost Stale',
        type: 1,
        flags: 0,
        direct_path: null,
        direct_path_len: -1,
        direct_path_hash_mode: -1,
        route_override_path: null,
        route_override_len: null,
        route_override_hash_mode: null,
        last_advert: null,
        lat: 41,
        lon: -73,
        last_seen: Math.floor(Date.now() / 1000) - 7 * 24 * 60 * 60 + 60,
        on_radio: false,
        favorite: false,
        last_contacted: null,
        last_read_at: null,
        first_seen: null,
      };

      const { rerender } = render(<MapView contacts={[contact]} focusedKey={null} />);

      expect(screen.getByText(/showing 1 contact heard in the last 7 days/i)).toBeInTheDocument();

      // Re-rendering alone must not recompute the cutoff — that was the memo
      // thrash this guards against (see "Reduce memo thrash on map update").
      rerender(<MapView contacts={[contact]} focusedKey={null} />);

      expect(screen.getByText(/showing 1 contact heard in the last 7 days/i)).toBeInTheDocument();
      expect(screen.getByText('Almost Stale')).toBeInTheDocument();
    } finally {
      vi.useRealTimers();
    }
  });

  describe('"heard since" filter', () => {
    function contactLastSeen(name: string, key: string, lastSeen: number | null): Contact {
      return {
        public_key: key.repeat(32),
        name,
        type: 1,
        flags: 0,
        direct_path: null,
        direct_path_len: -1,
        direct_path_hash_mode: -1,
        route_override_path: null,
        route_override_len: null,
        route_override_hash_mode: null,
        last_advert: null,
        lat: 40,
        lon: -74,
        last_seen: lastSeen,
        on_radio: false,
        favorite: false,
        last_contacted: null,
        last_read_at: null,
        first_seen: null,
      };
    }

    const nowSec = () => Math.floor(Date.now() / 1000);

    it('narrows to a relative preset and restores on a wider one', () => {
      const fresh = contactLastSeen('Fresh Node', 'aa', nowSec() - 60);
      const older = contactLastSeen('Older Node', 'bb', nowSec() - 5 * 60 * 60);

      render(<MapView contacts={[fresh, older]} />);

      // Default window is 7 days, so both are visible.
      expect(screen.getByText('Fresh Node')).toBeInTheDocument();
      expect(screen.getByText('Older Node')).toBeInTheDocument();

      fireEvent.click(screen.getByRole('button', { name: '<1h' }));

      expect(screen.getByText('Fresh Node')).toBeInTheDocument();
      expect(screen.queryByText('Older Node')).toBeNull();
      expect(screen.getByText(/heard in the last 1 hour/i)).toBeInTheDocument();

      fireEvent.click(screen.getByRole('button', { name: '<1d' }));

      expect(screen.getByText('Older Node')).toBeInTheDocument();
    });

    it('reveals contacts older than the previous 7-day ceiling under "All"', () => {
      const ancient = contactLastSeen('Ancient Node', 'cc', nowSec() - 30 * 24 * 60 * 60);

      render(<MapView contacts={[ancient]} />);

      // Previously the map capped at 7 days and this node was unreachable.
      expect(screen.queryByText('Ancient Node')).toBeNull();

      fireEvent.click(screen.getByRole('button', { name: 'All' }));

      expect(screen.getByText('Ancient Node')).toBeInTheDocument();
      expect(screen.getByText(/heard at any time/i)).toBeInTheDocument();
    });

    it('treats a custom datetime as local wall-clock time', () => {
      vi.useFakeTimers();
      try {
        vi.setSystemTime(new Date('2026-03-15T12:00:00'));

        // 11:00 and 13:00 local, either side of a 12:30 local cutoff.
        const before = contactLastSeen(
          'Before Cutoff',
          'dd',
          Math.floor(new Date('2026-03-15T11:00:00').getTime() / 1000)
        );
        const after = contactLastSeen(
          'After Cutoff',
          'ee',
          Math.floor(new Date('2026-03-15T13:00:00').getTime() / 1000)
        );

        render(<MapView contacts={[before, after]} />);

        fireEvent.click(screen.getByRole('button', { name: 'Custom' }));
        fireEvent.change(screen.getByLabelText(/heard since \(local time\)/i), {
          target: { value: '2026-03-15T12:30' },
        });

        expect(screen.getByText('After Cutoff')).toBeInTheDocument();
        expect(screen.queryByText('Before Cutoff')).toBeNull();
      } finally {
        vi.useRealTimers();
      }
    });

    it('always shows the focused contact even when it falls outside the window', () => {
      const stale = contactLastSeen('Stale Focus', 'ff', nowSec() - 30 * 24 * 60 * 60);

      render(<MapView contacts={[stale]} focusedKey={stale.public_key} />);

      fireEvent.click(screen.getByRole('button', { name: '<1h' }));

      expect(screen.getByText('Stale Focus')).toBeInTheDocument();
      expect(screen.getByText(/plus the focused contact/i)).toBeInTheDocument();
    });
  });

  it('excludes contacts whose public key is in blockedKeys', () => {
    const visible: Contact = {
      public_key: 'aa'.repeat(32),
      name: 'Visible',
      type: 1,
      flags: 0,
      direct_path: null,
      direct_path_len: -1,
      direct_path_hash_mode: -1,
      route_override_path: null,
      route_override_len: null,
      route_override_hash_mode: null,
      last_advert: null,
      lat: 40,
      lon: -74,
      last_seen: Math.floor(Date.now() / 1000),
      on_radio: false,
      favorite: false,
      last_contacted: null,
      last_read_at: null,
      first_seen: null,
    };
    const blocked: Contact = {
      public_key: 'bb'.repeat(32),
      name: 'Blocked',
      type: 2,
      flags: 0,
      direct_path: null,
      direct_path_len: -1,
      direct_path_hash_mode: -1,
      route_override_path: null,
      route_override_len: null,
      route_override_hash_mode: null,
      last_advert: null,
      lat: 41,
      lon: -73,
      last_seen: Math.floor(Date.now() / 1000),
      on_radio: false,
      favorite: false,
      last_contacted: null,
      last_read_at: null,
      first_seen: null,
    };

    render(<MapView contacts={[visible, blocked]} blockedKeys={['bb'.repeat(32)]} />);

    expect(screen.getByText('Visible')).toBeInTheDocument();
    expect(screen.queryByText('Blocked')).toBeNull();
  });

  it('excludes contacts whose name is in blockedNames', () => {
    const visible: Contact = {
      public_key: 'aa'.repeat(32),
      name: 'Visible',
      type: 1,
      flags: 0,
      direct_path: null,
      direct_path_len: -1,
      direct_path_hash_mode: -1,
      route_override_path: null,
      route_override_len: null,
      route_override_hash_mode: null,
      last_advert: null,
      lat: 40,
      lon: -74,
      last_seen: Math.floor(Date.now() / 1000),
      on_radio: false,
      favorite: false,
      last_contacted: null,
      last_read_at: null,
      first_seen: null,
    };
    const blocked: Contact = {
      public_key: 'cc'.repeat(32),
      name: 'BadActor',
      type: 2,
      flags: 0,
      direct_path: null,
      direct_path_len: -1,
      direct_path_hash_mode: -1,
      route_override_path: null,
      route_override_len: null,
      route_override_hash_mode: null,
      last_advert: null,
      lat: 41,
      lon: -73,
      last_seen: Math.floor(Date.now() / 1000),
      on_radio: false,
      favorite: false,
      last_contacted: null,
      last_read_at: null,
      first_seen: null,
    };

    render(<MapView contacts={[visible, blocked]} blockedNames={['BadActor']} />);

    expect(screen.getByText('Visible')).toBeInTheDocument();
    expect(screen.queryByText('BadActor')).toBeNull();
  });

  describe('Othex basemap and tiles', () => {
    it('defaults to the dark basemap under the Othex theme only', () => {
      expect(defaultLayerIdForTheme('othex')).toBe('dark');
      expect(defaultLayerIdForTheme('light')).toBe('light');
      expect(defaultLayerIdForTheme('original')).toBe('light');
    });

    it("keeps the user's explicit layer choice", () => {
      try {
        expect(getSavedLayerId()).toBeNull();
        localStorage.setItem('remoteterm-dark-map', 'false');
        expect(getSavedLayerId()).toBe('light');
        localStorage.setItem('remoteterm-map-layer', 'topographic');
        expect(getSavedLayerId()).toBe('topographic');
        localStorage.setItem('remoteterm-map-layer', 'nonsense');
        localStorage.removeItem('remoteterm-dark-map');
        expect(getSavedLayerId()).toBeNull();
      } finally {
        localStorage.clear();
      }
    });

    it('tile status: loading, repeated errors, recovery and reset', () => {
      let s = tileStatusReducer(TILE_IDLE, 'loading');
      expect(s.loading).toBe(true);
      expect(tileStatusReducer(s, 'loading')).toBe(s);
      for (let i = 0; i < TILE_FAIL_AFTER - 1; i++) s = tileStatusReducer(s, 'tileerror');
      expect(s.failed).toBe(false);
      s = tileStatusReducer(s, 'tileerror');
      expect(s.failed).toBe(true);
      s = tileStatusReducer(s, 'load');
      expect(s).toMatchObject({ loading: false, failed: true });
      s = tileStatusReducer(s, 'tileload');
      expect(s).toMatchObject({ errors: 0, failed: false });
      expect(tileStatusReducer(s, 'tileload')).toBe(s);
      expect(tileStatusReducer(s, 'reset')).toBe(TILE_IDLE);
    });

    it('dark map uses keyless OpenStreetMap tiles, tinted', () => {
      render(<MapView contacts={[]} />);
      const urls = screen
        .getAllByTestId('tile-layer')
        .map((el) => el.getAttribute('data-url') ?? '');
      expect(urls.some((u) => u.includes('cartocdn'))).toBe(false);
      const dark = screen
        .getAllByTestId('tile-layer')
        .find((el) => el.getAttribute('data-class') === 'othex-dark-tiles');
      expect(dark?.getAttribute('data-url')).toContain('tile.openstreetmap.org');
    });

    it('shows a retry banner after repeated tile errors, and Retry redraws the tiles', () => {
      render(<MapView contacts={[]} />);
      const darkTiles = screen
        .getAllByTestId('tile-layer')
        .find((el) => el.getAttribute('data-class') === 'othex-dark-tiles')!;
      for (let i = 0; i < TILE_FAIL_AFTER; i++) fireEvent.click(darkTiles);
      expect(screen.getByText('Map tiles did not load')).toBeInTheDocument();

      fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
      expect(screen.queryByText('Map tiles did not load')).toBeNull();
    });

    it('small screens move the marker legend into the legend sheet', () => {
      const original = window.matchMedia;
      window.matchMedia = ((query: string) => ({
        matches: query.includes('max-width: 639px'),
        media: query,
        onchange: null,
        addListener: () => {},
        removeListener: () => {},
        addEventListener: () => {},
        removeEventListener: () => {},
        dispatchEvent: () => false,
      })) as typeof window.matchMedia;
      try {
        render(<MapView contacts={[]} />);
        expect(screen.queryByRole('group', { name: 'Marker recency legend' })).toBeNull();
        fireEvent.click(screen.getByTestId('othex-map-legend-pill'));
        expect(screen.getByRole('group', { name: 'Marker recency legend' })).toBeInTheDocument();
      } finally {
        window.matchMedia = original;
      }
    });
  });

  describe('Othex 1.2.0 map polish', () => {
    function mapped(name: string, key: string, type = 1, lastSeen = Date.now() / 1000): Contact {
      return {
        public_key: key.repeat(32),
        name,
        type,
        flags: 0,
        direct_path: null,
        direct_path_len: -1,
        direct_path_hash_mode: -1,
        route_override_path: null,
        route_override_len: null,
        route_override_hash_mode: null,
        last_advert: null,
        lat: 40,
        lon: -74,
        last_seen: Math.floor(lastSeen),
        on_radio: false,
        favorite: false,
        last_contacted: null,
        last_read_at: null,
        first_seen: null,
      };
    }

    it('shows the title and the count in one header', () => {
      render(<MapView title="Map" contacts={[mapped('Ridge Relay', 'a1')]} />);
      const heading = screen.getByRole('heading', { name: 'Map' });
      expect(heading.parentElement).toHaveTextContent(/showing 1 contact heard/i);
    });

    it('gives every marker a 32 px tap circle above its visible dot', () => {
      render(<MapView contacts={[mapped('Ridge Relay', 'a1'), mapped('Bay Relay', 'b2', 2)]} />);
      const dots = screen.getAllByTestId('marker-dot');
      const hits = screen.getAllByTestId('marker-hit');
      expect(dots.map((d) => Number(d.dataset.radius))).toEqual([7, 10]);
      for (const hit of hits) {
        expect(Number(hit.dataset.radius) * 2).toBeGreaterThanOrEqual(24);
        expect(hit.dataset.fillOpacity).toBe('0');
      }
      // The popup (and its actions) live on the tap circle.
      expect(hits[0]).toHaveTextContent('Ridge Relay');
    });

    it('names the popup action for repeaters and rooms', () => {
      const onSelectContact = vi.fn();
      render(
        <MapView
          contacts={[mapped('Ridge Relay', 'a1', 2), mapped('Club Room', 'b2', 3)]}
          onSelectContact={onSelectContact}
        />
      );
      fireEvent.click(screen.getByRole('button', { name: 'Open repeater' }));
      expect(onSelectContact).toHaveBeenCalledWith(
        expect.objectContaining({ name: 'Ridge Relay' })
      );
      expect(screen.getByRole('button', { name: 'Open room' })).toBeInTheDocument();
      expect(screen.queryByRole('button', { name: /view packets/i })).toBeNull();
    });

    it('colors markers by signal when asked, and remembers it', async () => {
      localStorage.removeItem('othex-map-color-by-signal');
      nodesApi.mockResolvedValue([
        { public_key: 'A1'.repeat(32), snr: 7.5 },
        { public_key: 'b2'.repeat(32), snr: -9 },
      ]);
      render(
        <MapView
          contacts={[mapped('Ridge Relay', 'a1'), mapped('Bay Relay', 'b2'), mapped('Hill', 'c3')]}
        />
      );
      expect(nodesApi).not.toHaveBeenCalled();
      expect(screen.getByRole('group', { name: 'Marker recency legend' })).toBeInTheDocument();

      fireEvent.click(screen.getByRole('checkbox', { name: 'Color by signal' }));
      expect(localStorage.getItem('othex-map-color-by-signal')).toBe('1');
      expect(nodesApi).toHaveBeenCalledWith(7);
      expect(await screen.findByText('Last SNR 7.5 dB')).toBeInTheDocument();
      const fills = screen.getAllByTestId('marker-dot').map((d) => d.dataset.fillColor);
      expect(fills).toEqual([QUALITY_COLORS.good, QUALITY_COLORS.poor, QUALITY_COLORS.unknown]);
      const legend = screen.getByRole('group', { name: 'Marker signal legend' });
      expect(legend).toHaveTextContent('Good ≥5 dB');
      expect(screen.queryByRole('group', { name: 'Marker recency legend' })).toBeNull();
      localStorage.removeItem('othex-map-color-by-signal');
    });
  });
});
