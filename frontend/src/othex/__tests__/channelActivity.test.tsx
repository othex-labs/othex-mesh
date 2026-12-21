import { afterEach, describe, expect, it, vi } from 'vitest';
import { render, renderHook, screen, waitFor } from '@testing-library/react';

import {
  ChannelActivity,
  foldDays,
  lastDay,
  useChannelActivity,
  type ChannelActivityData,
} from '../chat/ChannelActivity';

const KEY = 'AB'.repeat(16);

/** A week of hours ending in the hour of `now`, with counts placed by local time. */
function week(now: Date, at: { daysAgo: number; hour: number; count: number }[]) {
  const lastHour = Math.floor(now.getTime() / 3_600_000) * 3600;
  const first = lastHour - 167 * 3600;
  const hourly = new Array(168).fill(0);
  for (const a of at) {
    const t =
      new Date(now.getFullYear(), now.getMonth(), now.getDate() - a.daysAgo, a.hour).getTime() /
      1000;
    hourly[Math.floor((t - first) / 3600)] += a.count;
  }
  return { first_hour: first, hourly } satisfies ChannelActivityData;
}

afterEach(() => vi.unstubAllGlobals());

describe('channel activity', () => {
  const now = new Date(2026, 11, 20, 15, 30);

  it('folds the hours into local days, oldest first', () => {
    const data = week(now, [
      { daysAgo: 0, hour: 9, count: 4 },
      { daysAgo: 0, hour: 0, count: 1 },
      { daysAgo: 1, hour: 23, count: 2 },
      { daysAgo: 6, hour: 18, count: 3 },
    ]);
    const days = foldDays(data, 7, now);
    expect(days).toHaveLength(7);
    expect(days.map((d) => d.count)).toEqual([3, 0, 0, 0, 0, 2, 5]);
    expect(days[6].start).toBe(new Date(2026, 11, 20).getTime() / 1000);
  });

  it('takes the last 24 hours for the trend line', () => {
    const data = week(now, [{ daysAgo: 0, hour: 15, count: 2 }]);
    const day = lastDay(data);
    expect(day).toHaveLength(24);
    expect(day[23]).toBe(2);
  });

  it('shows the day total, the trend line and the week bars', () => {
    const data = week(new Date(), [{ daysAgo: 0, hour: new Date().getHours(), count: 3 }]);
    render(<ChannelActivity data={data} />);
    expect(screen.getByText('Last 24 hours')).toBeInTheDocument();
    expect(
      screen.getByRole('img', { name: /Messages per hour, last 24 hours: 3 messages/ })
    ).toBeInTheDocument();
    expect(screen.getByRole('img', { name: /^Messages per day:/ })).toBeInTheDocument();
    expect(screen.getByText('3 messages')).toBeInTheDocument();
  });

  it('asks the server per channel and ignores a failure', async () => {
    const data = { first_hour: 0, hourly: [1] };
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce({ ok: true, json: () => Promise.resolve(data) })
      .mockRejectedValueOnce(new Error('offline'));
    vi.stubGlobal('fetch', fetchMock);
    const { result, rerender } = renderHook(({ k }) => useChannelActivity(k), {
      initialProps: { k: KEY as string | null },
    });
    await waitFor(() => expect(result.current).toEqual(data));
    expect(fetchMock.mock.calls[0][0]).toBe(`./api/othex/chats/channel-activity/${KEY}`);
    rerender({ k: 'CD'.repeat(16) });
    expect(result.current).toBeNull();
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2));
    expect(result.current).toBeNull();
  });
});
