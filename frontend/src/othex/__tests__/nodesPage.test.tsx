import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';

import type { DirectoryNode, NodeDetail, NodeMeta } from '../networkApi';
import type { LikelyRoute, NodeStats } from '../stats/api';

const mocks = vi.hoisted(() => ({
  nodes: vi.fn(),
  node: vi.fn(),
  signalHistory: vi.fn(),
  nodeMeta: vi.fn(),
  saveNodeMeta: vi.fn(),
  confirm: vi.fn(),
  requestTrace: vi.fn(),
  requestPathDiscovery: vi.fn(),
  nodeStats: vi.fn(),
  likelyRoute: vi.fn(),
  repeaters: vi.fn(),
  lookups: vi.fn(),
  switchFn: null as ((on: boolean) => void) | null,
  openNodePage: vi.fn(),
  leaveNodePage: vi.fn(),
  origin: null as { from: string; steps: number } | null,
}));

vi.mock('../networkApi', async (importOriginal) => {
  const real = await importOriginal<typeof import('../networkApi')>();
  return {
    ...real,
    othexApi: {
      ...real.othexApi,
      nodes: mocks.nodes,
      node: mocks.node,
      signalHistory: mocks.signalHistory,
      nodeMeta: mocks.nodeMeta,
      saveNodeMeta: mocks.saveNodeMeta,
    },
  };
});
vi.mock('../ConfirmDialog', () => ({
  confirmRadioAction: mocks.confirm,
  NOT_SENT_MESSAGE: 'Cancelled. Nothing was sent to the radio.',
}));
vi.mock('../../api', () => ({
  api: { requestTrace: mocks.requestTrace, requestPathDiscovery: mocks.requestPathDiscovery },
}));
vi.mock('../nav', () => ({
  useOthexShellContext: () => null,
  openMapFocus: vi.fn(),
  navigateOthex: vi.fn(),
}));
vi.mock('../navStore', async (importOriginal) => {
  const real = await importOriginal<typeof import('../navStore')>();
  return {
    ...real,
    openOthexPage: vi.fn(),
    openNodePage: mocks.openNodePage,
    leaveNodePage: mocks.leaveNodePage,
    getNodeOrigin: () => mocks.origin,
  };
});
vi.mock('../stats/api', async (importOriginal) => {
  const real = await importOriginal<typeof import('../stats/api')>();
  return {
    ...real,
    statsApi: {
      ...real.statsApi,
      node: mocks.nodeStats,
      likelyRoute: mocks.likelyRoute,
      repeaters: mocks.repeaters,
    },
  };
});
vi.mock('../chat/meshHeard', () => ({
  getAnalyzerLookups: mocks.lookups,
  analyzerSwitchHeard: () => null,
  analyzerSwitchLive: () => null,
  analyzerSwitchEpoch: () => 0,
  onAnalyzerSwitchWord: () => () => {},
  noteAnalyzerSwitchRead: () => {},
  onAnalyzerSwitch: (fn: (on: boolean) => void) => {
    mocks.switchFn = fn;
    return () => {
      mocks.switchFn = null;
    };
  },
}));

import NodesPage, { resetNodeListState } from '../pages/NodesPage';
import { resetAnalyzerLookupsForTests } from '../networkApi';

const NOW = Math.floor(Date.now() / 1000);
const RIDGE = 'ab'.repeat(32);
const FERN = 'cd'.repeat(32);

function dir(over: Partial<DirectoryNode>): DirectoryNode {
  return {
    public_key: RIDGE,
    name: 'Ridge Relay',
    type: 2,
    lat: null,
    lon: null,
    last_heard: NOW - 60,
    first_seen: NOW - 86400,
    last_advert: NOW - 60,
    hops: 0,
    adverts_heard: 3,
    snr: 5,
    ...over,
  };
}

function detail(key: string, name: string): NodeDetail {
  return {
    contact: {
      public_key: key,
      name,
      type: 1,
      lat: null,
      lon: null,
      last_seen: NOW - 120,
      last_advert: NOW - 120,
      first_seen: NOW - 86400,
    },
    advert_paths: [],
    heard_by: [],
    hears: [],
    days: 30,
  };
}

const meta = (key: string, over: Partial<NodeMeta> = {}): NodeMeta => ({
  public_key: key,
  favorite: false,
  note: '',
  updated_at: NOW,
  ...over,
});

beforeEach(() => {
  resetNodeListState();
  mocks.signalHistory.mockResolvedValue({
    public_key: FERN,
    days: 7,
    points: [],
    truncated: false,
  });
  mocks.nodeMeta.mockResolvedValue([]);
  mocks.confirm.mockResolvedValue(false);
  mocks.nodeStats.mockRejectedValue(new Error('not here'));
  mocks.likelyRoute.mockRejectedValue(new Error('not here'));
  mocks.repeaters.mockResolvedValue({ days: 7, repeaters: [], quiet: 0 });
  mocks.lookups.mockResolvedValue(false);
  resetAnalyzerLookupsForTests();
  mocks.origin = null;
});

afterEach(() => {
  vi.clearAllMocks();
});

describe('Nodes directory', () => {
  it('counts known nodes apart from those heard in 30 days', async () => {
    mocks.nodes.mockResolvedValue([
      dir({}),
      dir({ public_key: FERN, name: 'Fern Hollow', last_heard: NOW - 40 * 86400 }),
      dir({ public_key: 'ef'.repeat(32), name: 'Quiet Pine', last_heard: null }),
    ]);
    render(<NodesPage />);
    expect(await screen.findByText('3 known nodes · 1 heard in 30 days')).toBeInTheDocument();
  });

  it('lists nodes with filter counts and narrows to favorites', async () => {
    mocks.nodes.mockResolvedValue([
      dir({}),
      dir({ public_key: FERN, name: 'Fern Hollow', type: 1, hops: 2, snr: -2 }),
    ]);
    mocks.nodeMeta.mockResolvedValue([meta(FERN, { favorite: true })]);
    render(<NodesPage />);
    const list = await screen.findByRole('list', { name: 'Nodes' });
    await waitFor(() => expect(within(list).getAllByRole('listitem')).toHaveLength(2));
    const favChip = await screen.findByRole('button', { name: /Favorites\s*1/ });
    fireEvent.click(favChip);
    await waitFor(() => expect(within(list).getAllByRole('listitem')).toHaveLength(1));
    expect(within(list).getByText('Fern Hollow')).toBeInTheDocument();
  });
});

describe('Node detail', () => {
  it('keeps actions off until the loaded node is the one asked for', async () => {
    // The server answers with a different node: nothing may act on it.
    mocks.node.mockResolvedValue(detail(RIDGE, 'Ridge Relay'));
    render(<NodesPage arg={FERN} />);
    await screen.findByTestId('othex-node-tiles');
    expect(screen.getByRole('button', { name: /Trace/ })).toBeDisabled();
    expect(screen.getByRole('button', { name: /Discover path/ })).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Favorite node' })).toBeDisabled();
  });

  it('uses the key, not stale data, when the page changes node', async () => {
    mocks.node.mockImplementation(async (key: string) =>
      key === FERN ? detail(FERN, 'Fern Hollow') : detail(RIDGE, 'Ridge Relay')
    );
    const { rerender } = render(<NodesPage arg={FERN} />);
    expect(await screen.findByTestId('othex-node-detail')).toBeInTheDocument();
    await waitFor(() =>
      expect(screen.getByTestId('othex-node-detail')).toHaveAttribute('data-node-key', FERN)
    );
    rerender(<NodesPage arg={RIDGE.toUpperCase()} />);
    await waitFor(() =>
      expect(screen.getByTestId('othex-node-detail')).toHaveAttribute('data-node-key', RIDGE)
    );
    expect(screen.queryByText('Fern Hollow')).not.toBeInTheDocument();
  });

  it('cancelled trace and discover send nothing', async () => {
    mocks.node.mockResolvedValue(detail(FERN, 'Fern Hollow'));
    render(<NodesPage arg={FERN} />);
    const trace = await screen.findByRole('button', { name: /Trace/ });
    await waitFor(() => expect(trace).toBeEnabled());
    fireEvent.click(trace);
    expect(
      await screen.findByText('Cancelled. Nothing was sent to the radio.')
    ).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /Discover path/ }));
    await waitFor(() => expect(mocks.confirm).toHaveBeenCalledTimes(2));
    expect(mocks.confirm.mock.calls[0][0]).toMatchObject({ confirmLabel: 'Send trace' });
    expect(mocks.confirm.mock.calls[1][0]).toMatchObject({ confirmLabel: 'Find path' });
    expect(mocks.requestTrace).not.toHaveBeenCalled();
    expect(mocks.requestPathDiscovery).not.toHaveBeenCalled();
  });

  it('saves a favorite and a private note', async () => {
    mocks.node.mockResolvedValue(detail(FERN, 'Fern Hollow'));
    mocks.saveNodeMeta.mockImplementation(async (key: string, body: Partial<NodeMeta>) =>
      meta(key, { favorite: body.favorite ?? true, note: body.note ?? '' })
    );
    render(<NodesPage arg={FERN} />);
    const star = await screen.findByRole('button', { name: 'Favorite node' });
    expect(star).toHaveAttribute('aria-pressed', 'false');
    await waitFor(() => expect(star).toBeEnabled());
    fireEvent.click(star);
    await waitFor(() =>
      expect(screen.getByRole('button', { name: 'Favorite node' })).toHaveAttribute(
        'aria-pressed',
        'true'
      )
    );
    expect(mocks.saveNodeMeta).toHaveBeenCalledWith(FERN, { favorite: true });

    fireEvent.click(screen.getByRole('button', { name: /Private note/ }));
    const box = await screen.findByRole('textbox');
    expect(box).toHaveAttribute('maxlength', '280');
    fireEvent.change(box, { target: { value: 'On the water tower' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save note' }));
    await waitFor(() =>
      expect(mocks.saveNodeMeta).toHaveBeenLastCalledWith(FERN, { note: 'On the water tower' })
    );
  });

  it('keeps the note locked until saved notes load, with a retry', async () => {
    mocks.node.mockResolvedValue(detail(FERN, 'Fern Hollow'));
    mocks.nodeMeta.mockRejectedValueOnce(new Error('offline'));
    mocks.nodeMeta.mockResolvedValue([meta(FERN, { note: 'Owner is a friend' })]);
    render(<NodesPage arg={FERN} />);
    await screen.findByTestId('othex-node-tiles');
    fireEvent.click(await screen.findByRole('button', { name: /Private note/ }));
    const retry = await screen.findByRole('button', { name: 'Retry' });
    expect(screen.queryByRole('textbox')).toBeNull();
    expect(screen.queryByRole('button', { name: 'Save note' })).toBeNull();
    fireEvent.click(retry);
    const box = await screen.findByRole('textbox');
    expect(box).toHaveValue('Owner is a friend');
    expect(mocks.saveNodeMeta).not.toHaveBeenCalled();
  });

  it('keeps newer typing over a save reply and across closing the section', async () => {
    mocks.node.mockResolvedValue(detail(FERN, 'Fern Hollow'));
    let finish: (m: NodeMeta) => void = () => {};
    mocks.saveNodeMeta.mockImplementation(
      () => new Promise<NodeMeta>((resolve) => (finish = resolve))
    );
    render(<NodesPage arg={FERN} />);
    await screen.findByTestId('othex-node-tiles');
    fireEvent.click(await screen.findByRole('button', { name: /Private note/ }));
    const box = await screen.findByRole('textbox');
    fireEvent.change(box, { target: { value: 'Tower A' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save note' }));
    fireEvent.change(box, { target: { value: 'Tower A, north entrance' } });
    finish(meta(FERN, { note: 'Tower A' }));
    await waitFor(() => expect(screen.getByRole('status')).not.toHaveTextContent('Saving'));
    expect(screen.getByRole('textbox')).toHaveValue('Tower A, north entrance');
    expect(screen.getByRole('status')).not.toHaveTextContent('Saved');

    fireEvent.click(screen.getByRole('button', { name: /^Share/ }));
    await waitFor(() => expect(screen.queryByRole('textbox')).toBeNull());
    fireEvent.click(screen.getByRole('button', { name: /Private note/ }));
    expect(await screen.findByRole('textbox')).toHaveValue('Tower A, north entrance');
  });
});

function nodeStats(key: string): NodeStats {
  return {
    public_key: key,
    name: 'Fern Hollow',
    days: 30,
    detail_days: 30,
    today: { heard: 4, packets: 12, heard_by: 3, carried: 0, hops_median: 2 },
    daily: [
      {
        day: '2026-12-18',
        heard: 3,
        packets: 5,
        hops_p50: 1,
        snr_p50: 4,
        rssi_p50: -90,
        carried: 0,
        heard_by: 2,
        route_changes: 0,
      },
      {
        day: '2026-12-19',
        heard: 3,
        packets: 5,
        hops_p50: null,
        snr_p50: null,
        rssi_p50: null,
        carried: 0,
        heard_by: 0,
        route_changes: 0,
      },
      {
        day: '2026-12-20',
        heard: 3,
        packets: 5,
        hops_p50: 2,
        snr_p50: 5,
        rssi_p50: -88,
        carried: 0,
        heard_by: 3,
        route_changes: 2,
      },
    ],
    hops: { median: 2, best: 1, worst: 4, n: 40 },
    route_changes: 2,
    repeaters: [],
    heard_by: [],
    snr: { n: 9, median: 5.5, min: 1, max: 8 },
    rssi: { n: 9, median: -90, min: -101, max: -80 },
    last_active: NOW - 300,
    usual_gap_s: 3 * 3600,
    delivery: { sent: 10, acked: 9, pending: 1, rate: 0.9, rtt_p50_ms: 2100, attempts_avg: 1.2 },
  };
}

function likely(key: string): LikelyRoute {
  return {
    public_key: key,
    days: 7,
    source: 'heard',
    heard: 20,
    route: {
      path: 'ab12',
      hops: 2,
      count: 12,
      share: 0.6,
      last_at: NOW - 600,
      ambiguous: true,
      repeaters: [
        { prefix: 'ab', public_key: RIDGE, name: 'Ridge Relay' },
        { prefix: '12', public_key: null, name: null },
      ],
    },
    alternatives: [],
  };
}

describe('Nodes directory 1.2.0', () => {
  it('marks week-old nodes Quiet and sorts by traffic with a Relays count', async () => {
    const PINE = 'ef'.repeat(32);
    mocks.nodes.mockResolvedValue([
      dir({}),
      dir({ public_key: FERN, name: 'Fern Hollow', type: 1 }),
      dir({ public_key: PINE, name: 'Quiet Pine', last_heard: NOW - 9 * 86400 }),
    ]);
    mocks.repeaters.mockResolvedValue({
      days: 7,
      quiet: 0,
      repeaters: [
        {
          public_key: PINE,
          name: 'Quiet Pine',
          carried: 40,
          last_hop: null,
          snr_trend: [],
          last_active: null,
          usual_gap_s: null,
          quiet_after_s: null,
          silent_for_s: null,
          quiet: false,
        },
        {
          public_key: RIDGE,
          name: 'Ridge Relay',
          carried: 7,
          last_hop: null,
          snr_trend: [],
          last_active: null,
          usual_gap_s: null,
          quiet_after_s: null,
          silent_for_s: null,
          quiet: false,
        },
      ],
    });
    render(<NodesPage />);
    const list = await screen.findByRole('list', { name: 'Nodes' });
    await waitFor(() => expect(within(list).getAllByRole('listitem')).toHaveLength(3));
    expect(within(list).getByTitle('Not heard in 7 days')).toHaveTextContent('Quiet');
    expect(screen.getByRole('button', { name: /Quiet · 7d\s*1/ })).toBeInTheDocument();
    await waitFor(() => expect(within(list).getByText(/40 relays/)).toBeInTheDocument());
    fireEvent.change(screen.getByRole('combobox'), { target: { value: 'traffic' } });
    await waitFor(() =>
      expect(within(list).getAllByRole('listitem')[0]).toHaveTextContent('Quiet Pine')
    );
    expect(within(list).getAllByRole('listitem')[1]).toHaveTextContent('Ridge Relay');
    fireEvent.click(within(list).getAllByRole('button')[1]);
    expect(mocks.openNodePage).toHaveBeenCalledWith(RIDGE, 'nodes');
  });
});

describe('Node detail 1.2.0', () => {
  it('goes back to where it was opened from, else to All nodes', async () => {
    mocks.node.mockResolvedValue(detail(FERN, 'Fern Hollow'));
    mocks.origin = { from: 'map', steps: 1 };
    const { unmount } = render(<NodesPage arg={FERN} />);
    fireEvent.click(await screen.findByRole('button', { name: 'Back to map' }));
    expect(mocks.leaveNodePage).toHaveBeenCalledWith({ from: 'map', steps: 1 });
    unmount();
    mocks.origin = null;
    render(<NodesPage arg={FERN} />);
    fireEvent.click(await screen.findByRole('button', { name: 'All nodes' }));
    expect(mocks.leaveNodePage).toHaveBeenLastCalledWith(null);
  });

  it('shows the analyzer link only while lookups are on, for the loaded full key', async () => {
    mocks.node.mockResolvedValue(detail(FERN, 'Fern Hollow'));
    render(<NodesPage arg={FERN} />);
    await screen.findByTestId('othex-node-tiles');
    await waitFor(() => expect(mocks.lookups).toHaveBeenCalled());
    expect(screen.queryByText(/mesh analyzer/)).toBeNull();
    act(() => mocks.switchFn?.(true));
    const link = await screen.findByRole('link', { name: /Open in mesh analyzer/ });
    expect(link.getAttribute('href')).toContain(FERN);
    act(() => mocks.switchFn?.(false));
    await waitFor(() => expect(screen.queryByText(/mesh analyzer/)).toBeNull());
  });

  it('hides the analyzer link when the server answered for another node', async () => {
    mocks.lookups.mockResolvedValue(true);
    mocks.node.mockResolvedValue(detail(RIDGE, 'Ridge Relay'));
    render(<NodesPage arg={FERN} />);
    await screen.findByTestId('othex-node-tiles');
    await waitFor(() => expect(mocks.lookups).toHaveBeenCalled());
    expect(screen.queryByText(/mesh analyzer/)).toBeNull();
  });

  it('labels the path action Find path and keeps Discover path as its name', async () => {
    mocks.node.mockResolvedValue(detail(FERN, 'Fern Hollow'));
    render(<NodesPage arg={FERN} />);
    const btn = await screen.findByRole('button', { name: 'Discover path' });
    expect(btn).toHaveTextContent('Find path');
    expect(screen.getByText('Best hops')).toBeInTheDocument();
  });

  it('adds today, path stats and the likely route', async () => {
    mocks.node.mockResolvedValue(detail(FERN, 'Fern Hollow'));
    mocks.nodeStats.mockResolvedValue(nodeStats(FERN));
    mocks.likelyRoute.mockResolvedValue(likely(FERN));
    render(<NodesPage arg={FERN} />);
    expect(await screen.findByTestId('othex-node-today')).toHaveTextContent(
      '12 packets today · heard by 3'
    );
    expect(mocks.nodeStats).toHaveBeenCalledWith(FERN, 30, expect.anything());
    fireEvent.click(screen.getByRole('button', { name: /Path history/ }));
    const panel = await screen.findByTestId('othex-node-path-stats');
    expect(within(panel).getByText('Median').nextSibling).toHaveTextContent('2 hops');
    expect(within(panel).getByText('Best').nextSibling).toHaveTextContent('1 hop');
    expect(within(panel).getByText('Worst').nextSibling).toHaveTextContent('4 hops');
    expect(within(panel).getByTestId('othex-hop-trend')).toBeInTheDocument();
    expect(within(panel).getByText('2 in 30 days')).toBeInTheDocument();
    expect(within(panel).getByText(/90% delivered · 9 of 10 · 1 waiting/)).toBeInTheDocument();
    expect(within(panel).getByText(/median 5.5 dB \(1 to 8\)/)).toBeInTheDocument();
    const route = await within(panel).findByTestId('othex-likely-route');
    expect(route).toHaveTextContent('12 of packets in 7 days (60%)');
    expect(within(route).getByRole('list', { name: 'Likely route' })).toBeInTheDocument();
    expect(within(route).getByText(/marked uncertain/)).toBeInTheDocument();
  });

  it('lets a favorite set when it counts as quiet', async () => {
    mocks.node.mockResolvedValue(detail(FERN, 'Fern Hollow'));
    mocks.nodeMeta.mockResolvedValue([meta(FERN, { favorite: true })]);
    mocks.saveNodeMeta.mockImplementation(async (key: string, body: Partial<NodeMeta>) =>
      meta(key, { favorite: true, quiet_after: body.quiet_after })
    );
    render(<NodesPage arg={FERN} />);
    const section = await screen.findByRole('button', { name: /Quiet alert/ });
    expect(section).toHaveTextContent('After auto');
    fireEvent.click(section);
    const select = await screen.findByRole('combobox');
    await waitFor(() => expect(select).toBeEnabled());
    fireEvent.change(select, { target: { value: String(6 * 3600) } });
    await waitFor(() =>
      expect(mocks.saveNodeMeta).toHaveBeenCalledWith(FERN, { quiet_after: 6 * 3600 })
    );
    expect(
      await screen.findByText('Marked quiet after 6 hours without a word.')
    ).toBeInTheDocument();
  });

  it('has no quiet alert for a node that is not a favorite', async () => {
    mocks.node.mockResolvedValue(detail(FERN, 'Fern Hollow'));
    render(<NodesPage arg={FERN} />);
    await screen.findByTestId('othex-node-tiles');
    expect(screen.queryByRole('button', { name: /Quiet alert/ })).toBeNull();
  });
});
