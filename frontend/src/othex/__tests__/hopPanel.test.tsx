import { afterEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';

import { applyAnalyzerSwitchEvent, resetMeshHeardForTests } from '../chat/meshHeard';
import { HopPanel } from '../HopPanel';
import { resetAnalyzerLookupsForTests, type MessagePathReport } from '../networkApi';

const NOW = Math.floor(Date.now() / 1000);

function hop(over: Partial<MessagePathReport['paths'][number]['hops'][number]>) {
  return {
    index: 0,
    prefix: 'aa',
    public_key: null,
    name: null,
    type: 2,
    lat: null,
    lon: null,
    last_heard: null,
    method: null,
    ambiguous: false,
    distance_km: null,
    snr: null,
    rssi: null,
    candidates: [],
    ...over,
  };
}

const REPORT: MessagePathReport = {
  message_id: 7,
  outgoing: false,
  sender: {
    public_key: 'f1',
    name: 'Fern Hollow',
    type: 1,
    lat: 40.4,
    lon: -99.8,
    last_heard: NOW,
  },
  receiver: {
    public_key: 'b0',
    name: 'Base Camp',
    type: 1,
    lat: 40.3,
    lon: -100.0,
    last_heard: NOW,
  },
  packet_hash: 'deadbeefcafe0011',
  heard_count: 4,
  heard_by: [],
  paths: [
    {
      path: 'aabb',
      path_len: 2,
      heard_count: 3,
      first_heard: NOW - 60,
      last_heard: NOW - 30,
      snr: 6.5,
      rssi: -88,
      best_snr: 7,
      to_receiver_km: 4.2,
      total_km: 21.5,
      complete: true,
      hops: [
        hop({
          index: 0,
          prefix: 'aa',
          public_key: 'aa11',
          name: 'Ridge Relay',
          lat: 40.45,
          lon: -99.9,
          last_heard: NOW - 300,
          method: 'nearest_previous',
          ambiguous: true,
          distance_km: 8.1,
          candidates: [
            {
              public_key: 'aa11',
              name: 'Ridge Relay',
              type: 2,
              lat: 40.45,
              lon: -99.9,
              last_heard: NOW,
              distance_prev_km: 8.1,
              distance_next_km: 9,
              rejected: false,
              reason: null,
            },
            {
              public_key: 'aa99',
              name: 'Faraway Tower',
              type: 2,
              lat: 40.7,
              lon: -74,
              last_heard: NOW,
              distance_prev_km: 1500,
              distance_next_km: 1500,
              rejected: true,
              reason: '1500 km from the previous hop (over 250 km)',
            },
          ],
        }),
        hop({
          index: 1,
          prefix: 'bb',
          public_key: 'bb22',
          name: 'Harbor Repeater',
          last_heard: NOW - 60,
          method: 'unique',
          distance_km: 9.2,
        }),
      ],
    },
    {
      path: '',
      path_len: 0,
      heard_count: 1,
      first_heard: NOW - 20,
      last_heard: NOW - 20,
      snr: null,
      rssi: null,
      best_snr: null,
      to_receiver_km: null,
      total_km: null,
      complete: true,
      hops: [],
    },
  ],
};

function mockFetch(routes: Record<string, () => Promise<Response> | Response>) {
  // The analyzer link shows only while lookups are on: on unless a test says otherwise.
  const all = { './api/othex/analyzer/lookups': () => json({ enabled: true }), ...routes };
  const fetchMock = vi.fn((url: string) => {
    for (const [prefix, make] of Object.entries(all)) {
      if (url.startsWith(prefix)) return Promise.resolve(make());
    }
    return Promise.resolve(new Response('{"detail":"Not found"}', { status: 404 }));
  });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });

describe('HopPanel', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    resetAnalyzerLookupsForTests();
    resetMeshHeardForTests();
  });

  it('resolves hop names, groups paths as heard N times, and explains ruled-out matches', async () => {
    const fetchMock = mockFetch({
      './api/othex/messages/7/path': () => json(REPORT),
      './api/othex/analyzer/packet/': () =>
        json({
          available: true,
          hash: 'deadbeefcafe0011',
          found: true,
          observation_count: 2,
          observations: [
            {
              observer: 'Bayside Observer',
              region: 'TPA',
              snr: 4.5,
              rssi: -95,
              path: null,
              resolved_path: null,
              timestamp: null,
            },
          ],
          url: null,
        }),
    });
    render(<HopPanel messageId={7} />);

    const panel = await screen.findByTestId('othex-hop-panel');
    expect(panel).toHaveTextContent(
      'From Fern Hollow to Base Camp, heard 4× in total over 2 routes'
    );

    // shortest (direct, also latest) leads, then the strongest
    const routes = screen.getAllByTestId('othex-heard-path');
    expect(routes).toHaveLength(2);
    expect(routes[0]).toHaveTextContent('Shortest · Latest');
    expect(routes[0]).toHaveTextContent('Direct · heard 1×');
    expect(routes[1]).toHaveTextContent('Strongest');
    expect(routes[1]).toHaveTextContent('2 hops · heard 3×');
    const paths = [routes[1], routes[0]];
    // the route picture: sender -> repeaters -> our radio, in order
    const chain = within(paths[0]).getByRole('list', { name: 'Route from Fern Hollow' });
    expect(
      within(chain)
        .getAllByRole('listitem')
        .map((li) => li.textContent)
    ).toEqual(['Fern Hollow', 'toAARidge Relay?', 'toBBHarbor Repeater', 'SNR 6.5 dBtoBase Camp']);
    expect(within(paths[0]).getByRole('button', { name: 'Ridge Relay' })).toBeInTheDocument();
    expect(within(paths[0]).getByRole('button', { name: 'Harbor Repeater' })).toBeInTheDocument();
    expect(paths[0]).toHaveTextContent('SNR 6.5 dB');

    fireEvent.click(
      within(paths[0]).getByRole('button', { name: /Not sure: 1 other match for Ridge Relay/ })
    );
    expect(paths[0]).toHaveTextContent('Faraway Tower');
    expect(paths[0]).toHaveTextContent('ruled out: 1500 km from the previous hop (over 250 km)');

    const analyzer = await screen.findByTestId('othex-analyzer');
    await waitFor(() => expect(analyzer).toHaveTextContent('Seen 2 times on the mesh analyzer.'));
    expect(analyzer).not.toHaveTextContent(/observers/);
    fireEvent.click(within(analyzer).getByRole('button', { name: /Mesh analyzer/ }));
    expect(analyzer).toHaveTextContent('Bayside Observer (TPA)');
    expect(within(analyzer).getByTestId('othex-analyzer-showing')).toHaveTextContent(
      'Showing 1 of 2'
    );
    const link = within(analyzer).getByRole('link', { name: /mesh analyzer/ });
    expect(link).toHaveAttribute(
      'href',
      'https://analyzer.mc.flmesh.us/#/packets/deadbeefcafe0011'
    );
    expect(link).toHaveAttribute('rel', 'noopener noreferrer');
    expect(link).toHaveAttribute('target', '_blank');
    expect(fetchMock).toHaveBeenCalledWith(
      './api/othex/analyzer/packet/deadbeefcafe0011',
      expect.anything()
    );
  });

  it('says the analyzer is unavailable when the proxy fails soft', async () => {
    mockFetch({
      './api/othex/messages/7/path': () => json(REPORT),
      './api/othex/analyzer/packet/': () =>
        json({
          available: false,
          hash: 'deadbeefcafe0011',
          found: false,
          observation_count: 0,
          observations: [],
          url: null,
        }),
    });
    render(<HopPanel messageId={7} />);
    const analyzer = await screen.findByTestId('othex-analyzer');
    await waitFor(() => expect(analyzer).toHaveTextContent('Analyzer unavailable right now.'));
  });

  it('says the lookups are off when the switch is off', async () => {
    mockFetch({
      './api/othex/messages/7/path': () => json(REPORT),
      './api/othex/analyzer/packet/': () =>
        json({
          available: false,
          hash: 'deadbeefcafe0011',
          found: false,
          observation_count: 0,
          observations: [],
          url: null,
          skipped: true,
          lookups_off: true,
          detail: 'Analyzer lookups are off. Turn them on in Settings > Mesh analyzer.',
        }),
    });
    render(<HopPanel messageId={7} />);
    const analyzer = await screen.findByTestId('othex-analyzer');
    await waitFor(() =>
      expect(analyzer).toHaveTextContent('Analyzer lookups are off (Settings > Mesh analyzer).')
    );
    // 1.2.0: no link to the analyzer while lookups are off
    fireEvent.click(within(analyzer).getByRole('button', { name: /Mesh analyzer/ }));
    expect(within(analyzer).queryByRole('link')).not.toBeInTheDocument();
  });

  it('shows 8 observations, says how many more, and lists the rest on request (1.2.0)', async () => {
    const obs = Array.from({ length: 11 }, (_, i) => ({
      observer: `Acme Observer ${i + 1}`,
      region: null,
      snr: null,
      rssi: null,
      path: null,
      resolved_path: null,
      timestamp: null,
    }));
    mockFetch({
      './api/othex/messages/7/path': () => json(REPORT),
      './api/othex/analyzer/packet/': () =>
        json({
          available: true,
          hash: 'deadbeefcafe0011',
          found: true,
          observation_count: 14,
          observations: obs,
          url: null,
        }),
    });
    render(<HopPanel messageId={7} />);
    const analyzer = await screen.findByTestId('othex-analyzer');
    await waitFor(() => expect(analyzer).toHaveTextContent('Seen 14 times on the mesh analyzer.'));
    fireEvent.click(within(analyzer).getByRole('button', { name: /Mesh analyzer/ }));
    expect(within(analyzer).getAllByRole('listitem')).toHaveLength(8);
    expect(within(analyzer).getByTestId('othex-analyzer-showing')).toHaveTextContent(
      'Showing 8 of 14'
    );
    fireEvent.click(within(analyzer).getByRole('button', { name: 'Show all 11' }));
    expect(within(analyzer).getAllByRole('listitem')).toHaveLength(11);
    expect(within(analyzer).getByTestId('othex-analyzer-showing')).toHaveTextContent(
      'Showing 11 of 14'
    );
    expect(within(analyzer).getByRole('link', { name: /Open in mesh analyzer/ })).toHaveAttribute(
      'href',
      'https://analyzer.mc.flmesh.us/#/packets/deadbeefcafe0011'
    );
  });

  it('drops the analyzer link at once when lookups go off elsewhere, and asks again', async () => {
    let off = false;
    const found = {
      available: true,
      hash: 'deadbeefcafe0011',
      found: true,
      observation_count: 1,
      observations: [],
      url: null,
    };
    const fetchMock = mockFetch({
      './api/othex/messages/7/path': () => json(REPORT),
      './api/othex/analyzer/packet/': () =>
        json(
          off
            ? { ...found, available: false, found: false, observation_count: 0, lookups_off: true }
            : found
        ),
    });
    render(<HopPanel messageId={7} />);
    const analyzer = await screen.findByTestId('othex-analyzer');
    fireEvent.click(within(analyzer).getByRole('button', { name: /Mesh analyzer/ }));
    await waitFor(() =>
      expect(within(analyzer).getByRole('link', { name: /mesh analyzer/ })).toBeInTheDocument()
    );
    const asked = () =>
      fetchMock.mock.calls.filter(([url]) => url.startsWith('./api/othex/analyzer/packet/')).length;
    expect(asked()).toBe(1);

    // The switch event from another device arrives over the websocket.
    off = true;
    act(() => applyAnalyzerSwitchEvent({ enabled: false }));
    expect(within(analyzer).queryByRole('link')).not.toBeInTheDocument();
    await waitFor(() =>
      expect(analyzer).toHaveTextContent('Analyzer lookups are off (Settings > Mesh analyzer).')
    );
    expect(asked()).toBe(2);

    off = false;
    act(() => applyAnalyzerSwitchEvent({ enabled: true }));
    await waitFor(() => expect(analyzer).toHaveTextContent('Seen 1 time on the mesh analyzer.'));
    expect(within(analyzer).getByRole('link', { name: /mesh analyzer/ })).toBeInTheDocument();
    expect(asked()).toBe(3);
  });

  it('says the analyzer is unavailable when the proxy errors', async () => {
    mockFetch({
      './api/othex/messages/7/path': () => json(REPORT),
      './api/othex/analyzer/packet/': () => json({ detail: 'boom' }, 502),
    });
    render(<HopPanel messageId={7} />);
    const analyzer = await screen.findByTestId('othex-analyzer');
    await waitFor(() => expect(analyzer).toHaveTextContent('Analyzer unavailable right now.'));
  });

  it('stays calm when the hop report cannot load', async () => {
    mockFetch({ './api/othex/messages/7/path': () => json({ detail: 'Message not found' }, 404) });
    render(<HopPanel messageId={7} />);
    expect(await screen.findByText(/Hop details are not available right now/)).toBeInTheDocument();
  });

  it('shows the fallback (locally known routes) when the hop report fails', async () => {
    mockFetch({ './api/othex/messages/7/path': () => json({ detail: 'boom' }, 502) });
    render(<HopPanel messageId={7} fallback={<p>Local route here</p>} />);
    expect(await screen.findByText(/Hop details are not available right now/)).toBeInTheDocument();
    expect(screen.getByText('Local route here')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Retry' })).toBeInTheDocument();
  });

  it('draws the copied receiver reading once and ends each route at its own radio', async () => {
    const extra = {
      public_key: 'c3',
      name: 'Dock Radio',
      type: 1,
      lat: 40.2,
      lon: -100.1,
      last_heard: NOW,
    };
    const report: MessagePathReport = {
      ...REPORT,
      paths: [
        {
          ...REPORT.paths[0],
          receiver: extra,
          hops: [REPORT.paths[0].hops[0], { ...REPORT.paths[0].hops[1], snr: 6.5, rssi: -88 }],
        },
      ],
    };
    mockFetch({
      './api/othex/messages/7/path': () => json(report),
      './api/othex/analyzer/packet/': () => json({ found: false }),
    });
    render(<HopPanel messageId={7} />);
    const card = await screen.findByTestId('othex-heard-path');
    const chain = within(card).getByTestId('othex-hop-chain');
    expect(chain).toHaveTextContent('Dock Radio');
    expect(chain).not.toHaveTextContent('Base Camp');
    expect((chain.textContent ?? '').match(/6\.5 dB/g)).toHaveLength(1);
    expect(card).toHaveTextContent('into Dock Radio');
  });

  it('renders nothing without a message id', async () => {
    const fetchMock = mockFetch({});
    const { container } = render(<HopPanel />);
    await act(async () => {});
    expect(container).toBeEmptyDOMElement();
    expect(fetchMock).not.toHaveBeenCalled();
  });
});
