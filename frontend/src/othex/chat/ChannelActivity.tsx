// Othex: a channel's activity at a glance. The last day as a trend line, the last
// week as one bar per local day, from GET /api/othex/chats/channel-activity/KEY
// (messages per hour, oldest first).

import { useEffect, useState } from 'react';

import { Sparkline, StatTile } from '../ui';

export const CHANNEL_ACTIVITY_URL = './api/othex/chats/channel-activity';

export interface ChannelActivityData {
  /** Unix seconds of the first hour in `hourly`. */
  first_hour: number;
  hourly: number[];
}

export interface DayBar {
  /** Local midnight, unix seconds. */
  start: number;
  label: string;
  count: number;
}

const DAY = new Intl.DateTimeFormat(undefined, { weekday: 'short' });

/** The last `days` local days (oldest first), each with its message count. */
export function foldDays(data: ChannelActivityData, days = 7, now: Date = new Date()): DayBar[] {
  const out: DayBar[] = [];
  const today = new Date(now.getFullYear(), now.getMonth(), now.getDate());
  for (let i = days - 1; i >= 0; i--) {
    const d = new Date(today.getFullYear(), today.getMonth(), today.getDate() - i);
    out.push({ start: d.getTime() / 1000, label: DAY.format(d), count: 0 });
  }
  data.hourly.forEach((count, i) => {
    if (!count) return;
    const at = data.first_hour + i * 3600;
    for (let j = out.length - 1; j >= 0; j--) {
      if (at >= out[j].start) {
        out[j].count += count;
        return;
      }
    }
  });
  return out;
}

/** The last 24 hourly counts. */
export function lastDay(data: ChannelActivityData): number[] {
  return data.hourly.slice(-24);
}

export function useChannelActivity(channelKey: string | null): ChannelActivityData | null {
  const [answer, setAnswer] = useState<{ key: string; data: ChannelActivityData } | null>(null);
  useEffect(() => {
    if (!channelKey) return;
    let live = true;
    fetch(`${CHANNEL_ACTIVITY_URL}/${encodeURIComponent(channelKey)}`, {
      headers: { Accept: 'application/json' },
    })
      .then((res) => (res.ok ? (res.json() as Promise<ChannelActivityData>) : null))
      .then((data) => {
        if (live && data && Array.isArray(data.hourly)) setAnswer({ key: channelKey, data });
      })
      .catch(() => {});
    return () => {
      live = false;
    };
  }, [channelKey]);
  return channelKey && answer?.key === channelKey ? answer.data : null;
}

function plural(n: number): string {
  return `${n.toLocaleString()} message${n === 1 ? '' : 's'}`;
}

export function ChannelActivity({ data }: { data: ChannelActivityData }) {
  const day = lastDay(data);
  const dayTotal = day.reduce((a, b) => a + b, 0);
  const bars = foldDays(data);
  const weekTotal = bars.reduce((a, b) => a + b.count, 0);
  const peak = Math.max(1, ...bars.map((b) => b.count));
  return (
    <div className="flex flex-col gap-3" data-testid="channel-activity">
      <StatTile
        className="bg-surface-2"
        label="Last 24 hours"
        value={dayTotal.toLocaleString()}
        hint="Messages, hour by hour"
        sparkline={
          <Sparkline
            values={day}
            width={120}
            height={28}
            tone="info"
            label={`Messages per hour, last 24 hours: ${plural(dayTotal)}`}
          />
        }
      />
      <div className="flex flex-col gap-2 rounded-[10px] bg-surface-2 p-3">
        <div className="flex items-baseline justify-between text-sm text-muted-foreground">
          <span>Last 7 days</span>
          <span className="tabular-nums">{plural(weekTotal)}</span>
        </div>
        <div
          role="img"
          aria-label={`Messages per day: ${bars.map((b) => `${b.label} ${b.count}`).join(', ')}`}
          className="flex h-20 items-end gap-1.5"
        >
          {bars.map((b) => (
            <div key={b.start} className="flex h-full flex-1 flex-col justify-end">
              <div
                className="w-full rounded-t-[4px] bg-[hsl(var(--accent-teal))]"
                style={{
                  height: b.count ? `${Math.max(6, (b.count / peak) * 100)}%` : '2px',
                  opacity: b.count ? 0.85 : 0.3,
                }}
              />
            </div>
          ))}
        </div>
        <div className="flex gap-1.5" aria-hidden="true">
          {bars.map((b) => (
            <span key={b.start} className="flex-1 text-center text-xs text-muted-foreground">
              {b.label}
            </span>
          ))}
        </div>
      </div>
    </div>
  );
}
