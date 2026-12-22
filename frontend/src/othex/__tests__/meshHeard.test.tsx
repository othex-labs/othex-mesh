import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import type { Message } from '../../types';
import { DeliveryChip, OwnDelivery } from '../chat/DeliveryChip';
import {
  applyMeshHeardEvent,
  peekMeshHeard,
  resetMeshHeardForTests,
  type MeshHeard,
} from '../chat/meshHeard';
import { offersResend, sentLabel } from '../chat/messageMeta';

const URL = 'https://analyzer.mc.flmesh.us/#/packets/63afe935a1459022';

function rec(over: Partial<MeshHeard> = {}): MeshHeard {
  return {
    message_id: 7,
    hash: '63afe935a1459022',
    sent_at: 100,
    checks: 2,
    observers: 33,
    done: true,
    url: URL,
    ...over,
  };
}

describe('mesh heard labels', () => {
  it('adds the mesh count to the echoes', () => {
    expect(sentLabel({ type: 'CHAN', acked: 2 }, rec())).toMatchObject({
      text: '2 echoes · mesh 33',
      base: '2 echoes',
      tone: 'ok',
      mesh: { count: 33, url: URL },
    });
    expect(sentLabel({ type: 'CHAN', acked: 1 }, rec({ observers: 1 })).detail).toBe(
      '1 echo heard; the mesh analyzer saw it 1 time'
    );
  });

  it('no echo but seen on the mesh is ok, not "Not heard yet"', () => {
    expect(sentLabel({ type: 'CHAN', acked: 0 }, rec())).toMatchObject({
      text: 'mesh 33',
      base: null,
      tone: 'ok',
    });
  });

  it('keeps the plain words while unknown, unseen or switched off', () => {
    for (const mesh of [
      undefined,
      null,
      'loading' as const,
      rec({ observers: 0 }),
      rec({ observers: null, done: false }),
    ]) {
      expect(sentLabel({ type: 'CHAN', acked: 0 }, mesh)).toMatchObject({
        text: 'Not heard yet',
        tone: 'wait',
      });
      expect(sentLabel({ type: 'CHAN', acked: 2 }, mesh)).toMatchObject({
        text: '2 echoes',
        tone: 'ok',
      });
      expect(sentLabel({ type: 'CHAN', acked: 2 }, mesh).mesh).toBeFalsy();
    }
    expect(sentLabel({ type: 'PRIV', acked: 1 }, rec()).text).toBe('Delivered');
  });
});

describe('Resend with the mesh analyzer', () => {
  const msg = {
    type: 'CHAN' as const,
    outgoing: true,
    acked: 0,
    received_at: 100,
    sender_timestamp: 100,
  };

  it('is not offered while the mesh saw it, or before the last check', () => {
    expect(offersResend(msg, 500, rec())).toBe(false);
    expect(offersResend(msg, 500, rec({ observers: 0, done: false, checks: 1 }))).toBe(false);
    expect(offersResend(msg, 500, 'loading')).toBe(false);
  });

  it('is offered when neither echoes nor the mesh heard it after the last check', () => {
    expect(offersResend(msg, 500, rec({ observers: 0 }))).toBe(true);
    expect(offersResend(msg, 500, rec({ observers: null }))).toBe(true); // analyzer down
    expect(offersResend(msg, 105, rec({ observers: 0 }))).toBe(false); // still too soon
  });

  it('switched off: as before', () => {
    expect(offersResend(msg, 120, null)).toBe(true);
    expect(offersResend(msg, 105, null)).toBe(false);
    expect(offersResend({ ...msg, acked: 1 }, 500, rec({ observers: 0 }))).toBe(false);
  });
});

describe('the chip', () => {
  it('no analyzer link while lookups are off (1.2.0): plain "mesh 33" text', () => {
    render(
      <DeliveryChip
        label={sentLabel({ type: 'CHAN', acked: 2 }, rec({ url: null }))}
        onOpen={null}
      />
    );
    const plain = screen.getByTestId('mesh-heard-link');
    expect(plain).toHaveTextContent('mesh 33');
    expect(plain.tagName).toBe('SPAN');
    expect(plain).not.toHaveAttribute('href');
    expect(plain.querySelector('svg')).toBeNull();
  });

  it('"mesh 33" opens the analyzer page in a new tab; the echoes open the breakdown', () => {
    const onOpen = vi.fn();
    render(<DeliveryChip label={sentLabel({ type: 'CHAN', acked: 2 }, rec())} onOpen={onOpen} />);
    const link = screen.getByTestId('mesh-heard-link');
    expect(link).toHaveTextContent('mesh 33');
    expect(link).toHaveAttribute('href', URL);
    expect(link).toHaveAttribute('target', '_blank');
    expect(link).toHaveAttribute('rel', 'noopener noreferrer');
    expect(link).toHaveAccessibleName(/Seen 33 times on the mesh analyzer \(opens in a new tab\)/);
    // The external-link cue sits inside the link, hidden from screen readers.
    expect(link.querySelector('svg[aria-hidden="true"]')).not.toBeNull();
    fireEvent.click(link);
    expect(onOpen).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: /2 echoes heard.*Show delivery details/ }));
    expect(onOpen).toHaveBeenCalledTimes(1);
    expect(screen.getByTestId('delivery-chip')).toHaveTextContent('2 echoes·mesh 33');
  });

  it('with no echo, shows only "mesh 33" with a check', () => {
    render(<DeliveryChip label={sentLabel({ type: 'CHAN', acked: 0 }, rec())} onOpen={null} />);
    expect(screen.getByTestId('delivery-chip')).toHaveTextContent(/^mesh 33$/);
    expect(screen.queryByText('Not heard yet')).toBeNull();
  });
});

describe('OwnDelivery', () => {
  const message = (over: Partial<Message> = {}): Message =>
    ({
      id: 7,
      type: 'CHAN',
      conversation_key: 'AB'.repeat(16),
      text: 'MyNode: hi',
      sender_timestamp: 100,
      received_at: 100,
      paths: null,
      txt_type: 0,
      signature: null,
      outgoing: true,
      acked: 0,
      ...over,
    }) as Message;

  let fetchMock: ReturnType<typeof vi.fn>;
  beforeEach(() => {
    resetMeshHeardForTests();
    fetchMock = vi.fn();
    vi.stubGlobal('fetch', fetchMock);
  });
  afterEach(() => {
    vi.unstubAllGlobals();
    resetMeshHeardForTests();
  });

  it('fetches the record, then follows the pushed events', async () => {
    fetchMock.mockResolvedValue(
      new Response(
        JSON.stringify({
          enabled: true,
          items: [rec({ observers: null, checks: 0, done: false, sent_at: Date.now() / 1000 })],
        })
      )
    );
    const onResend = vi.fn();
    render(<OwnDelivery msg={message()} nowSeconds={500} onOpen={null} onResend={onResend} />);
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1));
    expect(String(fetchMock.mock.calls[0][0])).toBe('./api/othex/mesh-heard?ids=7');
    await waitFor(() => expect(peekMeshHeard(7)).toMatchObject({ checks: 0 }));
    expect(screen.getByText('Not heard yet')).toBeInTheDocument();
    expect(screen.queryByTestId('resend-chip')).toBeNull(); // checks still to come
    act(() => applyMeshHeardEvent(rec({ observers: 12, checks: 1, done: false })));
    expect(screen.getByTestId('mesh-heard-link')).toHaveTextContent('mesh 12');
    act(() => applyMeshHeardEvent(rec({ observers: 0, checks: 2, done: true })));
    expect(screen.getByTestId('resend-chip')).toBeInTheDocument();
  });

  it('no lookups (switch off): Resend as before', async () => {
    fetchMock.mockResolvedValue(new Response(JSON.stringify({ enabled: false, items: [] })));
    render(<OwnDelivery msg={message()} nowSeconds={500} onOpen={null} onResend={() => {}} />);
    await waitFor(() => expect(screen.getByTestId('resend-chip')).toBeInTheDocument());
    expect(peekMeshHeard(7)).toBeNull();
  });

  it('direct messages are not looked up', () => {
    render(
      <OwnDelivery
        msg={message({ type: 'PRIV', acked: 1 })}
        nowSeconds={500}
        onOpen={null}
        onResend={null}
      />
    );
    expect(screen.getByText('Delivered')).toBeInTheDocument();
    expect(fetchMock).not.toHaveBeenCalled();
  });
});

describe('Settings > Mesh analyzer', () => {
  afterEach(() => vi.unstubAllGlobals());

  it('reads the switch (off) and saves a change at once', async () => {
    const { AnalyzerSettings } = await import('../AnalyzerSettings');
    const fetchMock = vi.fn(async (_url: string, init?: RequestInit) =>
      init?.method === 'PUT'
        ? new Response(init.body as string)
        : new Response(JSON.stringify({ enabled: false }))
    );
    vi.stubGlobal('fetch', fetchMock);
    render(<AnalyzerSettings />);
    const sw = await screen.findByRole('switch', { name: 'Analyzer lookups' });
    await waitFor(() => expect(sw).not.toBeDisabled());
    expect(sw).toHaveAttribute('aria-checked', 'false');
    fireEvent.click(sw);
    await waitFor(() => expect(sw).toHaveAttribute('aria-checked', 'true'));
    const put = fetchMock.mock.calls.find(([, init]) => init?.method === 'PUT');
    expect(put?.[0]).toBe('./api/othex/analyzer/lookups');
    expect(put?.[1]?.body).toBe('{"enabled":true}');
  });

  it('says the switch is server-wide and what the analyzer receives', async () => {
    const { AnalyzerSettings } = await import('../AnalyzerSettings');
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => new Response(JSON.stringify({ enabled: false })))
    );
    const { container } = render(<AnalyzerSettings />);
    await screen.findByRole('switch', { name: 'Analyzer lookups' });
    const text = container.textContent ?? '';
    expect(text).toContain('One switch for this whole server');
    expect(text).toContain('bot replies included');
    expect(text).toContain(
      'packet’s short hash (a node page or search: the node’s key or the name searched) and this'
    );
  });
});
