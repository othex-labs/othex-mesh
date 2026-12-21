import { describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, within } from '@testing-library/react';

const nav = vi.hoisted(() => ({ openNodePage: vi.fn() }));
vi.mock('../nav', () => nav);

import { HearsGraph, hearsList } from '../HearsGraph';
import type { NetworkGraph } from '../networkApi';

const ME = 'a0'.repeat(32);
const RIDGE = 'b1'.repeat(32);
const FERN = 'c2'.repeat(32);
const COVE = 'd3'.repeat(32);

const node = (key: string, name: string, type = 1, is_self = false) => ({
  public_key: key,
  name,
  type,
  lat: null,
  lon: null,
  last_heard: null,
  is_self,
});

const GRAPH: NetworkGraph = {
  self_key: ME,
  days: 7,
  nodes: [
    node(ME, 'Base Camp', 1, true),
    node(RIDGE, 'Ridge Relay', 2),
    node(FERN, 'Fern Hollow'),
    node(COVE, 'Cove Point'),
  ],
  edges: [
    { source: RIDGE, target: ME, count: 9, last_heard: null, snr: 6, quality: 'good' },
    { source: ME, target: RIDGE, count: 2, last_heard: null, snr: null, quality: 'unknown' },
    { source: FERN, target: RIDGE, count: 4, last_heard: null, snr: null, quality: 'unknown' },
    { source: COVE, target: FERN, count: 1, last_heard: null, snr: null, quality: 'unknown' },
  ],
};

describe('HearsGraph', () => {
  it('builds a list with both directions merged, this radio first', () => {
    const rows = hearsList(GRAPH);
    expect(rows.map((r) => r.name)).toEqual([
      'Base Camp',
      'Ridge Relay',
      'Fern Hollow',
      'Cove Point',
    ]);
    expect(rows[0].links).toEqual([{ id: RIDGE, name: 'Ridge Relay', count: 11, snr: 6 }]);
    expect(rows[1].links.map((l) => l.name)).toEqual(['Base Camp', 'Fern Hollow']);
  });

  it('tap lights a node and its links; tap again clears', () => {
    render(<HearsGraph graph={GRAPH} />);
    const graph = screen.getByTestId('othex-hears-graph');
    expect(screen.getByRole('list', { name: 'Legend' })).toBeInTheDocument();
    const fern = within(graph).getByRole('button', { name: 'Fern Hollow' });
    fireEvent.click(fern);
    expect(fern).toHaveAttribute('aria-pressed', 'true');
    const lines = graph.querySelectorAll('line');
    expect([...lines].filter((l) => l.getAttribute('data-lit') === 'true')).toHaveLength(2);
    expect(screen.getByTestId('othex-hears-selected')).toHaveTextContent('2 links');
    expect(within(graph).getByRole('button', { name: 'Base Camp (this radio)' })).toHaveAttribute(
      'opacity',
      '0.3'
    );
    fireEvent.click(screen.getByRole('button', { name: 'Open node' }));
    expect(nav.openNodePage).toHaveBeenCalledWith(FERN);
    fireEvent.click(fern);
    expect(screen.queryByTestId('othex-hears-selected')).not.toBeInTheDocument();
  });

  it('offers the same data as a list', () => {
    render(<HearsGraph graph={GRAPH} />);
    fireEvent.click(screen.getByRole('button', { name: 'List' }));
    const list = screen.getByTestId('othex-hears-list');
    expect(within(list).getAllByRole('listitem')).toHaveLength(4);
    expect(list).toHaveTextContent('Ridge Relay (11×, SNR 6.0 dB)');
    expect(screen.queryByTestId('othex-hears-graph')).not.toBeInTheDocument();
  });
});
