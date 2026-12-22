import { act, renderHook } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import {
  WATCH_REFRESH_MS,
  invalidateWatchLine,
  resetWatchLineForTests,
  useWatchLine,
} from '../chat/watchLine';

const FERN = 'aa'.repeat(32);

function answer(packets: number) {
  return {
    ok: true,
    json: async () => ({
      nodes: [{ public_key: FERN, packets_today: packets, heard_by_today: 1 }],
    }),
  };
}

const flush = () => act(async () => {});

describe('watch line refresh (1.2.0)', () => {
  beforeEach(() => {
    vi.useFakeTimers();
    resetWatchLineForTests();
  });
  afterEach(() => {
    resetWatchLineForTests();
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it('asks again every few minutes while a row is mounted, so the day moves on', async () => {
    const fetchMock = vi.fn().mockResolvedValueOnce(answer(40)).mockResolvedValue(answer(0));
    vi.stubGlobal('fetch', fetchMock);
    const { result, unmount } = renderHook(() => useWatchLine(FERN, true));
    await flush();
    expect(result.current?.packets_today).toBe(40);

    // Past midnight the server's count starts over; the mounted row follows.
    await act(async () => {
      vi.advanceTimersByTime(WATCH_REFRESH_MS);
    });
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(result.current?.packets_today).toBe(0);

    unmount();
    await act(async () => {
      vi.advanceTimersByTime(3 * WATCH_REFRESH_MS);
    });
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it('asks again at once on a watch event, only while a row shows', async () => {
    const fetchMock = vi.fn().mockResolvedValueOnce(answer(3)).mockResolvedValue(answer(4));
    vi.stubGlobal('fetch', fetchMock);
    const { result, unmount } = renderHook(() => useWatchLine(FERN, true));
    await flush();
    act(() => invalidateWatchLine());
    await flush();
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(result.current?.packets_today).toBe(4);
    unmount();
    act(() => invalidateWatchLine());
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it('keeps the last good line when a later read fails', async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(answer(12))
      .mockResolvedValueOnce({ ok: false, json: async () => ({}) })
      .mockRejectedValue(new Error('offline'));
    vi.stubGlobal('fetch', fetchMock);
    const { result } = renderHook(() => useWatchLine(FERN, true));
    await flush();
    for (let i = 0; i < 2; i++) {
      await act(async () => {
        vi.advanceTimersByTime(WATCH_REFRESH_MS);
      });
    }
    expect(fetchMock).toHaveBeenCalledTimes(3);
    expect(result.current?.packets_today).toBe(12);
  });
});
