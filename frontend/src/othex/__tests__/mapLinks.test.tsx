import type { ReactNode } from 'react';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import type { NetworkGraph } from '../networkApi';

const { graphHours, openNodePage, map } = vi.hoisted(() => {
  const panes: Record<string, HTMLElement> = {};
  return {
    graphHours: vi.fn(),
    openNodePage: vi.fn(),
    map: {
      getPane: (name: string) => panes[name],
      createPane: (name: string) => (panes[name] = document.createElement('div')),
    },
  };
});

vi.mock('../networkApi', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../networkApi')>();
  return { ...actual, othexApi: { ...actual.othexApi, graphHours } };
});

vi.mock('../nav', () => ({ openNodePage: (key: string) => openNodePage(key) }));

vi.mock('react-leaflet', () => ({
  // Interactive (hit) lines become buttons so a test can "tap" a link.
  Polyline: ({
    eventHandlers,
    positions,
    pathOptions,
  }: {
    eventHandlers?: { click?: () => void };
    positions: [number, number][];
    pathOptions?: { weight?: number };
    children?: ReactNode;
  }) =>
    eventHandlers?.click ? (
      <button
        type="button"
        data-testid="map-link"
        data-weight={pathOptions?.weight}
        onClick={eventHandlers.click}
      >
        {`link ${positions.map((p) => p.join(',')).join(' to ')}`}
      </button>
    ) : (
      <span data-testid="map-line" />
    ),
  Tooltip: () => null,
  Marker: () => <span data-testid="map-arrow" />,
  useMap: () => map,
  useMapEvents: () => null,
}));

import { QUALITY_LABELS } from '../format';
import {
  MAX_GRAPH_HOURS,
  OthexMapLinks,
  OthexNodePopupLink,
  buildMapLinks,
  linkPathOptions,
  hoursForWindow,
  readLinkMode,
  screenAngle,
  selectMapLinks,
  type MapLink,
  type MapLinkEnd,
} from '../MapLinks';

const RIDGE = 'aa'.repeat(32);
const BAY = 'bb'.repeat(32);
const HARBOR = 'cc'.repeat(32);

function node(key: string, name: string, lat: number, lon: number) {
  return { public_key: key, name, type: 2, lat, lon, last_heard: null, is_self: false };
}

function graphOf(edges: NetworkGraph['edges']): NetworkGraph {
  return {
    self_key: HARBOR,
    nodes: [
      node(RIDGE, 'Ridge Relay', 40, -74),
      node(BAY, 'Bay Relay', 40.1, -74.1),
      node(HARBOR, 'Harbor Desk', 40.2, -74.2),
    ],
    edges,
    days: 1,
    hours: 24,
  };
}

function edge(
  source: string,
  target: string,
  count: number,
  snr: number | null = null,
  last = 100
) {
  return {
    source,
    target,
    count,
    last_heard: last,
    snr,
    quality: snr == null ? ('unknown' as const) : snr >= 5 ? ('good' as const) : ('fair' as const),
  };
}

function link(key: string, count: number, snr: number | null = null): MapLink {
  const [a, b] = key.split('|');
  return {
    key,
    a,
    b,
    aName: a,
    bName: b,
    positions: [
      [0, 0],
      [1, 1],
    ],
    count,
    aToB: count,
    bToA: 0,
    snr,
    quality: snr == null ? 'unknown' : 'good',
    lastHeard: null,
  };
}

describe('buildMapLinks', () => {
  it('folds both directions into one line and keeps the best signal', () => {
    const links = buildMapLinks(
      graphOf([
        edge(RIDGE, BAY, 5, null, 100),
        edge(BAY, RIDGE, 2, 7.5, 300),
        edge(BAY, RIDGE, 1, 3, 200),
      ])
    );
    expect(links).toHaveLength(1);
    const [l] = links;
    expect(l.key).toBe(`${RIDGE}|${BAY}`);
    expect(l.count).toBe(8);
    expect(l.aToB).toBe(5); // Bay heard Ridge
    expect(l.bToA).toBe(3); // Ridge heard Bay
    expect(l.snr).toBe(7.5);
    expect(l.quality).toBe('good');
    expect(l.lastHeard).toBe(300);
    expect(l.aName).toBe('Ridge Relay');
    expect(l.positions).toEqual([
      [40, -74],
      [40.1, -74.1],
    ]);
  });

  it('keeps only links whose both ends are visible markers, at the marker positions', () => {
    const visible = new Map<string, MapLinkEnd>([
      [RIDGE, { position: [41, -75] }],
      [BAY, { position: [41.5, -75.5] }],
    ]);
    const links = buildMapLinks(
      graphOf([edge(RIDGE, BAY, 1), edge(RIDGE, HARBOR, 9), edge(HARBOR, BAY, 9)]),
      visible
    );
    expect(links.map((l) => l.key)).toEqual([`${RIDGE}|${BAY}`]);
    expect(links[0].positions).toEqual([
      [41, -75],
      [41.5, -75.5],
    ]);
  });

  it('matches keys case-insensitively and skips self loops', () => {
    const links = buildMapLinks(graphOf([edge(RIDGE.toUpperCase(), BAY, 1), edge(BAY, BAY, 4)]));
    expect(links).toHaveLength(1);
    expect(links[0].a).toBe(RIDGE);
  });

  it('returns nothing without a graph', () => {
    expect(buildMapLinks(null)).toEqual([]);
  });
});

describe('selectMapLinks', () => {
  const many = Array.from({ length: 60 }, (_, i) =>
    link(`k${String(i).padStart(2, '0')}|z`, i + 1)
  );

  it('quiet keeps the 40 busiest plus every signal-bearing link', () => {
    const quietWithSignal = link('k99|q', 0, -2);
    const out = selectMapLinks([...many, quietWithSignal], { mode: 'quiet' });
    expect(out).toHaveLength(41);
    expect(out.some((l) => l.key === 'k99|q')).toBe(true);
    // The 20 quietest unsigned links are left out.
    expect(out.some((l) => l.count <= 20 && l.snr == null)).toBe(false);
  });

  it("always keeps the selected node's links, whatever the case", () => {
    const quiet = link('aa|sel', 0);
    const out = selectMapLinks([...many, quiet], { mode: 'quiet', selectedKey: 'SEL' });
    expect(out.some((l) => l.key === 'aa|sel')).toBe(true);
    expect(
      selectMapLinks([...many, quiet], { mode: 'quiet' }).some((l) => l.key === 'aa|sel')
    ).toBe(false);
  });

  it('honours a custom topN', () => {
    expect(selectMapLinks(many, { mode: 'quiet', topN: 5 }).map((l) => l.count)).toEqual([
      56, 57, 58, 59, 60,
    ]);
    expect(selectMapLinks(many, { mode: 'quiet', topN: 0 })).toEqual([]);
  });

  it('all keeps every link; off keeps none', () => {
    expect(selectMapLinks(many, { mode: 'all' })).toHaveLength(60);
    expect(selectMapLinks(many, { mode: 'off', selectedKey: 'z' })).toEqual([]);
  });

  it('drops duplicate keys', () => {
    const dup = [link('a|b', 3), link('a|b', 9), link('a|c', 1)];
    expect(selectMapLinks(dup, { mode: 'all' }).map((l) => l.key)).toEqual(['a|c', 'a|b']);
  });

  it('returns a stable order whatever the input order', () => {
    const tied = [link('m|n', 2), link('a|b', 2), link('c|d', 1, 4)];
    const forward = selectMapLinks(tied, { mode: 'quiet' }).map((l) => l.key);
    const backward = selectMapLinks([...tied].reverse(), { mode: 'quiet' }).map((l) => l.key);
    expect(forward).toEqual(['c|d', 'a|b', 'm|n']);
    expect(backward).toEqual(forward);
  });

  it('does not mutate its input', () => {
    const input = [link('m|n', 5), link('a|b', 1)];
    selectMapLinks(input, { mode: 'all' });
    expect(input.map((l) => l.key)).toEqual(['m|n', 'a|b']);
  });
});

describe('hoursForWindow', () => {
  it('maps the "Heard since" cutoff to whole hours', () => {
    const now = 1_000_000;
    expect(hoursForWindow(now - 3600, now)).toBe(1);
    expect(hoursForWindow(now - 24 * 3600, now)).toBe(24);
    expect(hoursForWindow(now - 7 * 24 * 3600, now)).toBe(168);
    expect(hoursForWindow(now - 90 * 60, now)).toBe(2);
  });

  it('clamps to the server range', () => {
    const now = 1_000_000_000;
    expect(hoursForWindow(null, now)).toBe(MAX_GRAPH_HOURS);
    expect(hoursForWindow(now - 365 * 24 * 3600, now)).toBe(MAX_GRAPH_HOURS);
    expect(hoursForWindow(now + 600, now)).toBe(1);
    expect(hoursForWindow(Number.NaN, now)).toBe(MAX_GRAPH_HOURS);
  });
});

describe('screenAngle', () => {
  it('points east, north and west on screen', () => {
    expect(screenAngle([0, 0], [0, 1])).toBeCloseTo(0);
    expect(screenAngle([0, 0], [1, 0])).toBeCloseTo(-90);
    expect(Math.abs(screenAngle([0, 1], [0, 0]))).toBeCloseTo(180);
  });
});

describe('readLinkMode', () => {
  afterEach(() => localStorage.clear());

  it('reads the saved mode and upgrades the old on/off values', () => {
    expect(readLinkMode()).toBe('quiet');
    localStorage.setItem('othex-map-links', 'on');
    expect(readLinkMode()).toBe('quiet');
    localStorage.setItem('othex-map-links', 'off');
    expect(readLinkMode()).toBe('off');
    localStorage.setItem('othex-map-links', 'all');
    expect(readLinkMode()).toBe('all');
  });
});

describe('OthexMapLinks', () => {
  const visible = new Map<string, MapLinkEnd>([
    [RIDGE, { position: [40, -74] }],
    [BAY, { position: [40.1, -74.1] }],
    [HARBOR, { position: [40.2, -74.2] }],
  ]);

  beforeEach(() => {
    localStorage.clear();
    graphHours.mockReset();
    openNodePage.mockReset();
    graphHours.mockResolvedValue(
      graphOf([edge(RIDGE, BAY, 5, 6, 100), edge(BAY, RIDGE, 2), edge(HARBOR, BAY, 1)])
    );
  });

  it('asks for the map window and opens a link card on tap', async () => {
    render(<OthexMapLinks hours={24} visible={visible} />);
    expect(graphHours).toHaveBeenCalledWith(24, expect.anything());
    const links = await screen.findAllByTestId('map-link');
    expect(links).toHaveLength(2);

    fireEvent.click(links[1]); // busiest last: Ridge and Bay
    const card = screen.getByTestId('othex-map-link-card');
    expect(card).toHaveTextContent('SNR 6.0 dB, good');
    expect(card).toHaveTextContent('Heard 7 times');
    expect(card).toHaveTextContent('Bay Relay heard Ridge Relay 5 times');
    expect(card).toHaveTextContent('Ridge Relay heard Bay Relay 2 times');
    // One overlay at a time: the legend steps aside for the card.
    expect(screen.queryByTestId('othex-map-legend')).toBeNull();

    fireEvent.click(screen.getByRole('button', { name: 'Bay Relay' }));
    expect(openNodePage).toHaveBeenCalledWith(BAY);

    fireEvent.click(screen.getByRole('button', { name: 'Close link details' }));
    expect(screen.queryByTestId('othex-map-link-card')).toBeNull();
    expect(screen.getByTestId('othex-map-legend')).toBeInTheDocument();
  });

  it("drops the old window's links while a new window loads", async () => {
    const { rerender } = render(<OthexMapLinks hours={24} visible={visible} />);
    expect(await screen.findAllByTestId('map-link')).toHaveLength(2);
    graphHours.mockReturnValue(new Promise(() => {}));
    rerender(<OthexMapLinks hours={1} visible={visible} />);
    expect(graphHours).toHaveBeenLastCalledWith(1, expect.anything());
    expect(screen.queryAllByTestId('map-link')).toHaveLength(0);
  });

  it.each([false, true])('gives every link a 44 px tap corridor (compact %s)', async (compact) => {
    render(<OthexMapLinks hours={24} visible={visible} compact={compact} />);
    for (const link of await screen.findAllByTestId('map-link')) {
      expect(Number(link.dataset.weight)).toBeGreaterThanOrEqual(44);
    }
  });

  it("draws direction arrows on the selected node's links", async () => {
    render(<OthexMapLinks hours={24} visible={visible} selectedKey={HARBOR.toUpperCase()} />);
    await screen.findAllByTestId('map-link');
    // Harbor -> Bay only (one direction heard).
    expect(screen.getAllByTestId('map-arrow')).toHaveLength(1);
  });

  it('only links between visible markers are drawn', async () => {
    const two = new Map([...visible].filter(([k]) => k !== HARBOR));
    render(<OthexMapLinks hours={24} visible={two} />);
    expect(await screen.findAllByTestId('map-link')).toHaveLength(1);
  });

  it('small screens: legend pill opens a sheet, and a link card replaces it', async () => {
    render(
      <OthexMapLinks hours={24} visible={visible} compact markerLegend={<p>Marker colors</p>} />
    );
    const pill = await screen.findByTestId('othex-map-legend-pill');
    await waitFor(() => expect(pill).toHaveTextContent('2 links'));
    expect(screen.queryByText('Marker colors')).toBeNull();

    fireEvent.click(pill);
    expect(screen.getByRole('dialog', { name: 'Map legend' })).toBeInTheDocument();
    expect(screen.getByText('Marker colors')).toBeInTheDocument();
    expect(screen.queryByTestId('othex-map-legend-pill')).toBeNull();

    fireEvent.click(screen.getAllByTestId('map-link')[0]);
    expect(screen.queryByRole('dialog', { name: 'Map legend' })).toBeNull();
    expect(screen.getByTestId('othex-map-link-card')).toBeInTheDocument();

    fireEvent.keyDown(window, { key: 'Escape' });
    expect(screen.queryByTestId('othex-map-link-card')).toBeNull();
    expect(screen.getByTestId('othex-map-legend-pill')).toBeInTheDocument();
  });

  it('persists the mode, and stops loading while links are off', async () => {
    render(<OthexMapLinks hours={24} visible={visible} />);
    await screen.findAllByTestId('map-link');
    expect(graphHours).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByRole('button', { name: 'Off' }));
    expect(localStorage.getItem('othex-map-links')).toBe('off');
    expect(screen.queryAllByTestId('map-link')).toHaveLength(0);
    expect(screen.getByText('Links hidden')).toBeInTheDocument();

    await act(async () => {});
    expect(graphHours).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByRole('button', { name: 'All links' }));
    expect(localStorage.getItem('othex-map-links')).toBe('all');
    expect(await screen.findAllByTestId('map-link')).toHaveLength(2);
    expect(graphHours).toHaveBeenCalledTimes(2);
  });
});

describe('map link polish (1.2.0)', () => {
  beforeEach(() => {
    localStorage.clear();
    graphHours.mockReset();
    graphHours.mockReturnValue(new Promise(() => {}));
  });

  it('caps ordinary lines at 3 px and selected lines at 5 px', () => {
    for (const count of [1, 10, 1000, 1e6]) {
      expect(linkPathOptions(count, 'good', false, false).weight).toBeLessThanOrEqual(3);
      expect(linkPathOptions(count, 'good', true, true).weight).toBeLessThanOrEqual(5);
    }
    expect(linkPathOptions(1000, 'good', true, true).weight).toBe(5);
  });

  it('fades unselected and unknown lines, and keeps unknown lines dashed', () => {
    const plain = linkPathOptions(3, 'fair', false, false);
    const unknown = linkPathOptions(3, 'unknown', false, false);
    const behind = linkPathOptions(3, 'fair', false, true);
    const lit = linkPathOptions(3, 'unknown', true, true);
    expect(plain.opacity).toBeLessThanOrEqual(0.6);
    expect(unknown.opacity).toBeLessThan(plain.opacity);
    expect(behind.opacity).toBeLessThan(unknown.opacity);
    expect(unknown.dashArray).toBe('4 6');
    expect(lit).toMatchObject({ opacity: 1, dashArray: undefined });
  });

  it('labels the signal bands without overlap', () => {
    expect(QUALITY_LABELS.good).toBe('Good ≥5 dB');
    expect(QUALITY_LABELS.fair).toBe('Fair −5 to <5 dB');
    expect(QUALITY_LABELS.poor).toBe('Poor <−5 dB');
  });

  it('notes the 90-day link history only for the longest window', () => {
    const { rerender } = render(<OthexMapLinks hours={24} />);
    expect(screen.getByText('Fair −5 to <5 dB')).toBeInTheDocument();
    expect(screen.queryByText(/last 90 days/)).toBeNull();
    rerender(<OthexMapLinks hours={MAX_GRAPH_HOURS} />);
    expect(screen.getByText(/links cover the last 90 days/i)).toBeInTheDocument();
  });

  it('popup action reads View node and opens the node page', () => {
    render(<OthexNodePopupLink publicKey={RIDGE} />);
    fireEvent.click(screen.getByRole('button', { name: 'View node' }));
    expect(openNodePage).toHaveBeenCalledWith(RIDGE);
  });
});
