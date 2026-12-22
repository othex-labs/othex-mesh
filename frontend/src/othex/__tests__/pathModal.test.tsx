import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import type React from 'react';
import { render, screen, fireEvent, waitFor, act, within } from '@testing-library/react';

import type { Contact } from '../../types';
import { CONTACT_TYPE_REPEATER } from '../../types';

const nav = vi.hoisted(() => ({ openNodePage: vi.fn() }));
vi.mock('../nav', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../nav')>()),
  openNodePage: nav.openNodePage,
}));
const confirm = vi.hoisted(() => ({ confirmRadioAction: vi.fn() }));
vi.mock('../ConfirmDialog', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../ConfirmDialog')>()),
  confirmRadioAction: confirm.confirmRadioAction,
}));
// The stub stands in for a hop report that failed: it shows the fallback.
vi.mock('../HopPanel', () => ({
  HopPanel: ({ messageId, fallback }: { messageId?: number; fallback?: React.ReactNode }) =>
    messageId == null ? null : <div data-testid="hop-panel-stub">{fallback}</div>,
}));

import { PathModal, hopChainFromResolved } from '../../components/PathModal';
import { resolvePath } from '../../utils/pathUtils';
import { peekMeshHeard, resetMeshHeardForTests, type MeshHeard } from '../chat/meshHeard';

const ANALYZER = 'https://analyzer.mc.flmesh.us/#/packets/63afe935a1459022';
function meshRec(over: Partial<MeshHeard> = {}): MeshHeard {
  return {
    message_id: 7,
    hash: '63afe935a1459022',
    sent_at: 100,
    checks: 2,
    observers: 33,
    done: true,
    ask_again_in: null,
    url: ANALYZER,
    ...over,
  };
}
/** The server's answer for message 7; null: analyzer lookups off. */
let meshAnswer: MeshHeard | null = null;

function contact(key: string, name: string, extra: Partial<Contact> = {}): Contact {
  return {
    public_key: key,
    name,
    type: CONTACT_TYPE_REPEATER,
    flags: 0,
    direct_path: null,
    direct_path_len: -1,
    direct_path_hash_mode: -1,
    last_advert: null,
    lat: null,
    lon: null,
    last_seen: null,
    on_radio: false,
    favorite: false,
    last_contacted: null,
    last_read_at: null,
    first_seen: null,
    ...extra,
  };
}

const KELP = 'AB' + '1'.repeat(62);
const DUNE_A = 'CD' + '2'.repeat(62);
const DUNE_B = 'CD' + '3'.repeat(62);
const contacts = [
  contact(KELP, 'Kelp Point RPT'),
  contact(DUNE_A, 'Dune A RPT'),
  contact(DUNE_B, 'Dune B RPT'),
];
const sender = {
  name: 'Fern Hollow',
  publicKeyOrPrefix: 'EE' + '4'.repeat(62),
  lat: null,
  lon: null,
};
const paths = [{ path: 'ABCD', path_len: 2, received_at: 1_700_000_000, snr: 6.5, rssi: -80 }];

describe('PathModal (Othex look)', () => {
  beforeEach(() => {
    nav.openNodePage.mockReset();
    confirm.confirmRadioAction.mockReset();
    resetMeshHeardForTests();
    meshAnswer = null;
    vi.stubGlobal(
      'fetch',
      vi.fn(
        async () =>
          new Response(
            JSON.stringify({ enabled: meshAnswer !== null, items: meshAnswer ? [meshAnswer] : [] })
          )
      )
    );
  });
  afterEach(() => {
    vi.unstubAllGlobals();
    resetMeshHeardForTests();
  });

  it('maps a resolved route to a hop chain with ambiguous candidates', () => {
    const resolved = resolvePath('ABCD', sender, contacts, null, 2);
    const nodes = hopChainFromResolved(resolved, sender.publicKeyOrPrefix, { snr: 6.5 });
    expect(nodes.map((n) => n.role)).toEqual(['start', 'hop', 'hop', 'end']);
    expect(nodes[1]).toMatchObject({ name: 'Kelp Point RPT', publicKey: KELP, ambiguous: false });
    expect(nodes[2].ambiguous).toBe(true);
    expect(nodes[2].candidates).toHaveLength(1);
    expect(nodes[3].snr).toBe(6.5);
  });

  it('without a message id shows each route as a chain; tapping a node opens it', () => {
    const onClose = vi.fn();
    render(
      <PathModal
        open
        onClose={onClose}
        paths={paths}
        senderInfo={sender}
        contacts={contacts}
        config={null}
      />
    );
    expect(screen.getByText('Message route')).toBeInTheDocument();
    expect(screen.getByTestId('othex-local-route')).toBeInTheDocument();
    expect(screen.getByTestId('othex-hop-chain')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /Kelp Point RPT/ }));
    expect(onClose).toHaveBeenCalled();
    expect(nav.openNodePage).toHaveBeenCalledWith(KELP);
  });

  const renderResend = (onResend = vi.fn(), onClose = vi.fn(), withPaths = paths) => {
    render(
      <PathModal
        open
        onClose={onClose}
        paths={withPaths}
        senderInfo={sender}
        contacts={contacts}
        config={null}
        messageId={7}
        isOutgoingChan
        isResendable
        onResend={onResend}
      />
    );
    return { onResend, onClose };
  };

  it('with a failed hop report still shows the locally known routes', () => {
    renderResend();
    expect(screen.getByTestId('hop-panel-stub')).toContainElement(
      screen.getByTestId('othex-local-route')
    );
  });

  it.each([
    ['Resend', /^Resend Only/, false],
    ['Resend as new', /^Resend as new/, true],
  ] as const)('%s asks first; Cancel sends nothing', async (_label, name, fresh) => {
    confirm.confirmRadioAction.mockResolvedValue(false);
    const { onResend, onClose } = renderResend();
    fireEvent.click(await screen.findByRole('button', { name }));
    await act(async () => {});
    expect(confirm.confirmRadioAction).toHaveBeenCalledTimes(1);
    expect(onResend).not.toHaveBeenCalled();
    expect(onClose).not.toHaveBeenCalled();

    confirm.confirmRadioAction.mockResolvedValue(true);
    fireEvent.click(screen.getByRole('button', { name }));
    await waitFor(() => expect(onResend).toHaveBeenCalledTimes(1));
    expect(onResend).toHaveBeenCalledWith(7, fresh);
    expect(onClose).toHaveBeenCalled();
  });

  it('resend buttons use the teal fill, never red', async () => {
    renderResend();
    await screen.findByRole('button', { name: /^Resend Only/ });
    for (const b of screen.getAllByRole('button', { name: /^Resend/ })) {
      expect(b.className).toContain('bg-primary');
      expect(b.className).not.toContain('destructive');
    }
  });

  // Othex 1.1.7: what the mesh analyzer saw decides the byte-perfect Resend.
  it('once the mesh heard it: no byte-perfect Resend; Resend as new warns', async () => {
    meshAnswer = meshRec({ observers: 33 });
    confirm.confirmRadioAction.mockResolvedValue(false);
    renderResend();
    const asNew = await screen.findByRole('button', { name: /^Resend as new/ });
    await waitFor(() => expect(asNew).toHaveTextContent('The mesh saw it 33 times'));
    expect(screen.queryByRole('button', { name: /^Resend Only/ })).toBeNull();
    fireEvent.click(asNew);
    await act(async () => {});
    expect(confirm.confirmRadioAction.mock.calls[0][0].sends).toContain(
      'already saw this message 33 times'
    );
  });

  it('no byte-perfect Resend while the checks are still running', async () => {
    meshAnswer = meshRec({ observers: null, done: false, checks: 1, ask_again_in: 50 });
    renderResend();
    await screen.findByRole('button', { name: /^Resend as new/ });
    await waitFor(() => expect(peekMeshHeard(7)).toMatchObject({ checks: 1 }));
    expect(screen.queryByRole('button', { name: /^Resend Only/ })).toBeNull();
  });

  it('checked and not heard: Resend is offered, with the plain note', async () => {
    meshAnswer = meshRec({ observers: 0 });
    renderResend();
    expect(await screen.findByRole('button', { name: /^Resend Only/ })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /^Resend as new/ })).toHaveTextContent(
      'Shows as a duplicate to others'
    );
  });

  it('no echoes, lookups off: the count stays, the analyzer link does not (1.2.0)', async () => {
    meshAnswer = meshRec({ observers: 33, url: null });
    renderResend(vi.fn(), vi.fn(), []);
    const block = await screen.findByTestId('othex-mesh-block');
    expect(block).toHaveTextContent('Mesh analyzer: seen 33 times');
    expect(within(block).queryByRole('link')).not.toBeInTheDocument();
  });

  it('no echoes: shows the analyzer count and its page', async () => {
    meshAnswer = meshRec({ observers: 33 });
    renderResend(vi.fn(), vi.fn(), []);
    const block = await screen.findByTestId('othex-mesh-block');
    expect(block).toHaveTextContent('Mesh analyzer: seen 33 times');
    const link = screen.getByRole('link', { name: /Open in mesh analyzer/ });
    expect(link).toHaveAttribute('href', ANALYZER);
    expect(link).toHaveAttribute('target', '_blank');
    expect(link).toHaveAttribute('rel', 'noopener noreferrer');
    expect(
      screen.getByText(/No echo heard here, but the mesh analyzer saw it 33 times/)
    ).toBeInTheDocument();
  });

  it.each([
    [meshRec({ observers: 0 }), 'Mesh analyzer: not seen'],
    [meshRec({ observers: null }), 'Mesh analyzer: no answer'],
    [
      meshRec({ observers: null, done: false, checks: 0, ask_again_in: 13 }),
      'Mesh analyzer: checking',
    ],
  ])('no echoes, %#: says what the analyzer answered', async (answer, words) => {
    meshAnswer = answer;
    renderResend(vi.fn(), vi.fn(), []);
    expect(await screen.findByTestId('othex-mesh-block')).toHaveTextContent(words);
  });

  it('lookups off: no mesh block, Resend as before', async () => {
    renderResend(vi.fn(), vi.fn(), []);
    expect(await screen.findByRole('button', { name: /^Resend Only/ })).toBeInTheDocument();
    expect(screen.queryByTestId('othex-mesh-block')).toBeNull();
    expect(screen.getByText(/No echoes heard yet/)).toBeInTheDocument();
  });
});
