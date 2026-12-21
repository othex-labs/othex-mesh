import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';

import type { DirectoryNode, NodeDetail, NodeMeta } from '../networkApi';

const mocks = vi.hoisted(() => ({
  nodes: vi.fn(),
  node: vi.fn(),
  signalHistory: vi.fn(),
  nodeMeta: vi.fn(),
  saveNodeMeta: vi.fn(),
  confirm: vi.fn(),
  requestTrace: vi.fn(),
  requestPathDiscovery: vi.fn(),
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
  openNodePage: vi.fn(),
  navigateOthex: vi.fn(),
}));
vi.mock('../navStore', () => ({ openOthexPage: vi.fn() }));

import NodesPage, { resetNodeListState } from '../pages/NodesPage';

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
    expect(screen.getByRole('button', { name: 'Add to favorites' })).toBeDisabled();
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
    const star = await screen.findByRole('button', { name: 'Add to favorites' });
    await waitFor(() => expect(star).toBeEnabled());
    fireEvent.click(star);
    await screen.findByRole('button', { name: 'Remove from favorites' });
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
