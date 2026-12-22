import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { DeliveryChip, ResendChip } from '../chat/DeliveryChip';
import {
  GROUP_GAP_SECONDS,
  bestSnr,
  dayLabel,
  isNewDay,
  offersResend,
  receivedLabel,
  sentLabel,
  startsGroup,
} from '../chat/messageMeta';

const at = (y: number, m: number, d: number, h = 12, min = 0) =>
  new Date(y, m - 1, d, h, min).getTime() / 1000;

describe('delivery labels', () => {
  it('words incoming routes instead of (d/1/1)', () => {
    expect(receivedLabel(null)).toBeNull();
    expect(receivedLabel([{ path: '', path_len: 0, received_at: 1 }])?.text).toBe('Direct');
    expect(receivedLabel([{ path: 'AABBCC', path_len: 3, received_at: 1 }])?.text).toBe('3 hops');
    expect(receivedLabel([{ path: 'AA', path_len: 1, received_at: 1 }])?.text).toBe('1 hop');
    const many = receivedLabel([
      { path: 'AA', path_len: 1, received_at: 1 },
      { path: '', path_len: 0, received_at: 1 },
      { path: 'AABB', path_len: null, received_at: 1 },
    ]);
    expect(many?.text).toBe('Direct · 3 routes');
    expect(many?.detail).toBe('Heard 3 times, direct, 1 hop, 2 hops');
    expect(receivedLabel([{ path: 'AABB', path_len: 1, received_at: 1 }], '2B')?.text).toBe(
      '1 hop · 2B'
    );
  });

  it('words our sends: delivered, echoes, waiting', () => {
    expect(sentLabel({ type: 'PRIV', acked: 1 }).text).toBe('Delivered');
    expect(sentLabel({ type: 'PRIV', acked: 0 }).text).toBe('Sent');
    expect(sentLabel({ type: 'CHAN', acked: 1 }).text).toBe('1 echo');
    expect(sentLabel({ type: 'CHAN', acked: 2 }).text).toBe('2 echoes');
  });

  it('adds the best signal when it is known (1.2.0)', () => {
    const echo = (snr: number | null) => ({ path: 'AA', path_len: 1, received_at: 1, snr });
    const two = sentLabel({ type: 'CHAN', acked: 2, paths: [echo(-3.5), echo(6)] });
    expect(two.text).toBe('2 echoes · best 6 dB');
    expect(two.detail).toBe('2 echoes heard, best SNR 6 dB: repeaters passed it on');
    expect(sentLabel({ type: 'CHAN', acked: 1, paths: [echo(-3.5)] }).text).toBe(
      '1 echo · -3.5 dB'
    );
    expect(sentLabel({ type: 'CHAN', acked: 1, paths: [echo(null)] }).text).toBe('1 echo');
    const meshed = sentLabel(
      { type: 'CHAN', acked: 2, paths: [echo(1), echo(4)] },
      { observers: 9, done: true, url: null }
    );
    expect(meshed.text).toBe('2 echoes · best 4 dB · mesh 9');
    expect(meshed.base).toBe('2 echoes · best 4 dB');
    expect(receivedLabel([{ path: 'AABBCC', path_len: 3, received_at: 1, snr: 7.25 }])?.text).toBe(
      '3 hops · 7.3 dB'
    );
    expect(
      receivedLabel([
        { path: '', path_len: 0, received_at: 1, snr: -2 },
        { path: 'AA', path_len: 1, received_at: 1, snr: 5 },
      ])?.text
    ).toBe('Direct · 2 routes · best 5 dB');
    expect(bestSnr([echo(null)])).toBeNull();
    expect(sentLabel({ type: 'CHAN', acked: 0 })).toMatchObject({
      text: 'Not heard yet',
      tone: 'wait',
    });
  });

  it('offers Resend only on an unanswered channel send after a short wait', () => {
    const base = { type: 'CHAN' as const, outgoing: true, acked: 0, received_at: 100 };
    expect(offersResend({ ...base, sender_timestamp: 100 }, 105)).toBe(false);
    expect(offersResend({ ...base, sender_timestamp: 100 }, 120)).toBe(true);
    expect(offersResend({ ...base, sender_timestamp: 100, acked: 1 }, 500)).toBe(false);
    expect(offersResend({ ...base, sender_timestamp: 100, type: 'PRIV' }, 500)).toBe(false);
    expect(offersResend({ ...base, sender_timestamp: null }, 500)).toBe(true);
  });

  it('the chip opens the breakdown and Resend is a visible button', () => {
    const onOpen = vi.fn();
    render(
      <>
        <DeliveryChip label={sentLabel({ type: 'CHAN', acked: 2 })} onOpen={onOpen} />
        <ResendChip onOpen={onOpen} />
      </>
    );
    fireEvent.click(screen.getByRole('button', { name: /2 echoes heard.*Show delivery details/ }));
    fireEvent.click(screen.getByTestId('resend-chip'));
    expect(onOpen).toHaveBeenCalledTimes(2);
    expect(screen.getByText('Resend')).toBeInTheDocument();
  });
});

describe('days and groups', () => {
  const now = new Date(2026, 11, 20, 15, 0);

  it('labels days in plain words', () => {
    expect(dayLabel(at(2026, 12, 20, 9), now)).toBe('Today');
    expect(dayLabel(at(2026, 12, 19, 23), now)).toBe('Yesterday');
    expect(dayLabel(at(2026, 12, 16), now)).toBe('Wednesday');
    expect(dayLabel(at(2026, 12, 1), now)).toBe('Tue, Dec 1');
    expect(dayLabel(at(2025, 12, 1), now)).toBe('Mon, Dec 1, 2025');
  });

  it('starts a day at local midnight', () => {
    expect(isNewDay(null, at(2026, 12, 20))).toBe(true);
    expect(isNewDay(at(2026, 12, 19, 23, 59), at(2026, 12, 20, 0, 1))).toBe(true);
    expect(isNewDay(at(2026, 12, 20, 1), at(2026, 12, 20, 23))).toBe(false);
  });

  it('starts a group on a new sender, a new day or a 10 minute pause', () => {
    const t = at(2026, 12, 20, 10);
    expect(startsGroup(null, { received_at: t }, true)).toBe(true);
    expect(startsGroup({ received_at: t }, { received_at: t + 60 }, false)).toBe(true);
    expect(startsGroup({ received_at: t }, { received_at: t + 60 }, true)).toBe(false);
    expect(startsGroup({ received_at: t }, { received_at: t + GROUP_GAP_SECONDS }, true)).toBe(
      false
    );
    expect(startsGroup({ received_at: t }, { received_at: t + GROUP_GAP_SECONDS + 1 }, true)).toBe(
      true
    );
    expect(
      startsGroup(
        { received_at: at(2026, 12, 19, 23, 58) },
        { received_at: at(2026, 12, 20, 0, 1) },
        true
      )
    ).toBe(true);
  });
});
