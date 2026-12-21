import { describe, it, expect, vi, beforeEach } from 'vitest';
import type React from 'react';
import { render, screen, fireEvent, waitFor, act } from '@testing-library/react';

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

  const renderResend = (onResend = vi.fn(), onClose = vi.fn()) => {
    render(
      <PathModal
        open
        onClose={onClose}
        paths={paths}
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
    fireEvent.click(screen.getByRole('button', { name }));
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

  it('resend buttons use the teal fill, never red', () => {
    renderResend();
    for (const b of screen.getAllByRole('button', { name: /^Resend/ })) {
      expect(b.className).toContain('bg-primary');
      expect(b.className).not.toContain('destructive');
    }
  });
});
