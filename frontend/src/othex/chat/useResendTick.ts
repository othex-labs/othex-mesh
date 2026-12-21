// Othex: the current time (seconds), refreshed when the next unanswered channel
// send reaches the point where Resend is offered, then set again for the one after
// it. No timer runs otherwise.

import { useEffect, useState } from 'react';

import type { Message } from '../../types';
import { RESEND_HINT_AFTER_SECONDS } from './messageMeta';

/** Only sends this recent get a timer; older ones already show Resend. */
const WATCH_SECONDS = 10 * 60;

export function useResendTick(messages: readonly Message[], enabled: boolean): number {
  const [now, setNow] = useState(() => Math.floor(Date.now() / 1000));
  useEffect(() => {
    if (!enabled) return;
    const t = Math.floor(Date.now() / 1000);
    let soonest = Infinity;
    for (const m of messages) {
      if (!m.outgoing || m.type !== 'CHAN' || m.acked > 0) continue;
      const sentAt = m.sender_timestamp ?? m.received_at;
      const due = sentAt + RESEND_HINT_AFTER_SECONDS;
      if (due > t && t - sentAt < WATCH_SECONDS) soonest = Math.min(soonest, due);
    }
    if (t !== now) setNow(t);
    if (soonest === Infinity) return;
    const timer = window.setTimeout(
      () => setNow(Math.floor(Date.now() / 1000)),
      Math.max(0, soonest * 1000 - Date.now()) + 50
    );
    return () => window.clearTimeout(timer);
    // `now` is a dependency so each firing schedules the next deadline.
  }, [messages, enabled, now]);
  return now;
}
