import { describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, within } from '@testing-library/react';

import { HopChain, hopChainFromPath, pickRouteHighlights } from '../HopChain';
import type { HeardPath, NodeSummary } from '../networkApi';

const NOW = 1_800_000_000;
const node = (key: string, name: string): NodeSummary => ({
  public_key: key,
  name,
  type: 2,
  lat: null,
  lon: null,
  last_heard: NOW,
});

function path(over: Partial<HeardPath>): HeardPath {
  return {
    path: '',
    path_len: 0,
    heard_count: 1,
    first_heard: NOW,
    last_heard: NOW,
    snr: null,
    rssi: null,
    best_snr: null,
    hops: [],
    to_receiver_km: null,
    total_km: null,
    complete: true,
    ...over,
  };
}

const hop = (
  index: number,
  prefix: string,
  key: string | null,
  name: string | null,
  extra = {}
) => ({
  index,
  prefix,
  public_key: key,
  name,
  type: 2,
  lat: null,
  lon: null,
  last_heard: NOW,
  method: null,
  ambiguous: false,
  distance_km: null,
  snr: null,
  rssi: null,
  candidates: [],
  ...extra,
});

describe('hopChainFromPath', () => {
  it('runs sender -> hops -> receiver with the last leg SNR on the receiver', () => {
    const p = path({
      path: 'aabb',
      path_len: 2,
      snr: 5.5,
      rssi: -90,
      hops: [
        hop(0, 'aa', 'aa11', 'Ridge Relay', {
          ambiguous: true,
          candidates: [
            {
              ...node('aa11', 'Ridge Relay'),
              distance_prev_km: 3,
              distance_next_km: 4,
              rejected: false,
              reason: null,
            },
            {
              ...node('aa22', 'Bay Relay'),
              distance_prev_km: 12.5,
              distance_next_km: 9,
              rejected: false,
              reason: null,
            },
            {
              ...node('aa33', 'Far Relay'),
              distance_prev_km: 900,
              distance_next_km: 900,
              rejected: true,
              reason: 'too far',
            },
          ],
        }),
        hop(1, 'bb', null, null),
      ],
    });
    const nodes = hopChainFromPath(p, node('f1', 'Fern Hollow'), node('b0', 'Harbor Desk'));
    expect(nodes.map((n) => [n.role, n.name])).toEqual([
      ['start', 'Fern Hollow'],
      ['hop', 'Ridge Relay'],
      ['hop', 'Unknown repeater'],
      ['end', 'Harbor Desk'],
    ]);
    expect(nodes[1].ambiguous).toBe(true);
    expect(nodes[1].candidates).toEqual([
      {
        publicKey: 'aa22',
        name: 'Bay Relay',
        ruledOut: false,
        detail: '12.5 km from the previous hop',
      },
      { publicKey: 'aa33', name: 'Far Relay', ruledOut: true, detail: 'ruled out: too far' },
    ]);
    expect(nodes[2].unknown).toBe(true);
    expect(nodes[3].snr).toBe(5.5);
    expect(nodes[0].snr).toBeUndefined();
  });

  it('a direct path is just sender and receiver', () => {
    const nodes = hopChainFromPath(path({ snr: 9 }), node('f1', 'Fern Hollow'), {
      ...node('b0', 'x'),
      name: null,
    });
    expect(nodes.map((n) => n.name)).toEqual(['Fern Hollow', 'This radio']);
  });
});

describe('HopChain', () => {
  it('opens a node, and the ? chip shows the other candidates', () => {
    const onOpen = vi.fn();
    render(
      <HopChain
        label="Trace to Ridge Relay"
        onOpenNode={onOpen}
        nodes={[
          { role: 'start', publicKey: 'b0', name: 'Harbor Desk' },
          {
            publicKey: 'aa11',
            name: 'Ridge Relay',
            prefix: 'aa',
            snr: 4,
            ambiguous: true,
            candidates: [
              { publicKey: 'aa22', name: 'Bay Relay', detail: '12 km from the previous hop' },
            ],
          },
          { prefix: 'cc', name: 'Unknown repeater', unknown: true, snr: -12 },
        ]}
      />
    );
    const list = screen.getByRole('list', { name: 'Trace to Ridge Relay' });
    expect(within(list).getAllByRole('listitem')).toHaveLength(3);
    fireEvent.click(screen.getByRole('button', { name: 'Ridge Relay' }));
    expect(onOpen).toHaveBeenCalledWith('aa11');
    // unknown hops are not buttons
    expect(screen.queryByRole('button', { name: /Unknown repeater/ })).toBeNull();
    const q = screen.getByRole('button', { name: 'Not sure: 1 other match for Ridge Relay' });
    expect(q).toHaveAttribute('aria-expanded', 'false');
    fireEvent.click(q);
    expect(q).toHaveAttribute('aria-expanded', 'true');
    expect(screen.getByText(/12 km from the previous hop/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Bay Relay' }));
    expect(onOpen).toHaveBeenLastCalledWith('aa22');
    fireEvent.click(q);
    expect(screen.queryByText(/12 km from the previous hop/)).toBeNull();
    expect(list).toHaveTextContent('SNR -12.0 dB');
  });

  it('renders plain chips without onOpenNode and nothing for an empty route', () => {
    const { container, rerender } = render(
      <HopChain nodes={[{ publicKey: 'aa11', name: 'Ridge Relay' }]} />
    );
    expect(screen.queryByRole('button')).toBeNull();
    rerender(<HopChain nodes={[]} />);
    expect(container).toBeEmptyDOMElement();
  });
});

describe('pickRouteHighlights', () => {
  it('tags shortest, strongest and latest, merging tags on one route', () => {
    const paths = [
      path({
        hops: [hop(0, 'aa', 'a', 'A'), hop(1, 'bb', 'b', 'B')],
        best_snr: 8,
        last_heard: NOW - 50,
      }),
      path({ hops: [hop(0, 'aa', 'a', 'A')], snr: 2, last_heard: NOW - 10 }),
      path({
        hops: [hop(0, 'cc', 'c', 'C'), hop(1, 'dd', 'd', 'D'), hop(2, 'ee', 'e', 'E')],
        last_heard: NOW - 99,
      }),
    ];
    expect(pickRouteHighlights(paths)).toEqual([
      { index: 1, tags: ['Shortest', 'Latest'] },
      { index: 0, tags: ['Strongest'] },
    ]);
  });

  it('skips strongest when nothing has a reading and breaks ties by latest', () => {
    const paths = [path({ last_heard: NOW - 5 }), path({ last_heard: NOW })];
    expect(pickRouteHighlights(paths)).toEqual([{ index: 1, tags: ['Shortest', 'Latest'] }]);
    expect(pickRouteHighlights([])).toEqual([]);
  });
});
