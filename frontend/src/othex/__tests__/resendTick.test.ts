import { act, renderHook } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import type { Message } from '../../types';
import { RESEND_HINT_AFTER_SECONDS } from '../chat/messageMeta';
import { useResendTick } from '../chat/useResendTick';

const T0 = 1_800_000_000;

function sent(id: number, at: number): Message {
  return {
    id,
    type: 'CHAN',
    conversation_key: 'AB'.repeat(16),
    text: 'Me: on my way',
    sender_timestamp: at,
    received_at: at,
    paths: null,
    txt_type: 0,
    signature: null,
    sender_key: null,
    outgoing: true,
    acked: 0,
    sender_name: null,
  };
}

describe('Othex: resend hint timer', () => {
  afterEach(() => vi.useRealTimers());

  it('moves on at every unanswered send deadline, not only the first', () => {
    vi.useFakeTimers();
    vi.setSystemTime(T0 * 1000);
    const messages = [sent(1, T0), sent(2, T0 + 5)];
    const { result } = renderHook(() => useResendTick(messages, true));
    expect(result.current).toBe(T0);

    act(() => vi.advanceTimersByTime(RESEND_HINT_AFTER_SECONDS * 1000 + 100));
    expect(result.current).toBe(T0 + RESEND_HINT_AFTER_SECONDS);

    // Nothing else happens (no new message, no echo): the second deadline still fires.
    act(() => vi.advanceTimersByTime(5000));
    expect(result.current).toBe(T0 + 5 + RESEND_HINT_AFTER_SECONDS);

    // Past every deadline no timer is left running.
    expect(vi.getTimerCount()).toBe(0);
  });
});
