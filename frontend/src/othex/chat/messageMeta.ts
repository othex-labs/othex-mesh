// Othex: the small words around a message. Delivery in plain words ("Delivered",
// "2 echoes", "Direct", "3 hops") instead of ✓2, ? and (d/1/1); day separators;
// and when a new group starts (another sender, or a 10 minute pause).

import type { Message, MessagePath } from '../../types';
import { getHopCount } from '../../utils/pathUtils';
import type { MeshHeard } from './meshHeard';

/** A pause this long (seconds) starts a new group, even from the same sender. */
export const GROUP_GAP_SECONDS = 10 * 60;
/** An unanswered channel send offers Resend after this long (seconds). */
export const RESEND_HINT_AFTER_SECONDS = 15;

export type DeliveryTone = 'ok' | 'wait' | 'none';

export interface DeliveryLabel {
  /** What the bubble shows, e.g. "Delivered", "2 echoes", "Direct", "3 hops". */
  text: string;
  /** Longer words for screen readers and the tooltip. */
  detail: string;
  tone: DeliveryTone;
  /** Othex 1.1.7: the echo part alone ("2 echoes"), when the mesh part follows it. */
  base?: string | null;
  /** Othex 1.1.7: the mesh analyzer saw the send this many times; `url` is its page. */
  mesh?: { count: number; url: string | null } | null;
}

/**
 * What is known about a channel send on the wider mesh: a MeshHeard record,
 * null when there are no analyzer lookups for it (switch off), 'loading' while
 * the record is on its way, undefined when the caller does not track it.
 */
export type MeshInfo = Pick<MeshHeard, 'observers' | 'done' | 'url'> | null | 'loading' | undefined;

/** How often the mesh analyzer saw it; 0 while unknown or off. */
export function meshCount(mesh: MeshInfo): number {
  return mesh && mesh !== 'loading' ? (mesh.observers ?? 0) : 0;
}

/**
 * The byte-perfect Resend is allowed by the analyzer: lookups off, or the
 * last check is done and the mesh did not see it. Never while still unknown.
 */
export function meshAllowsResend(mesh: MeshInfo): boolean {
  if (mesh === 'loading') return false;
  return !mesh || (mesh.done && meshCount(mesh) === 0);
}

function plural(n: number, one: string, many: string): string {
  return `${n} ${n === 1 ? one : many}`;
}

/** The strongest SNR among the routes (or echoes), or null when none carries one. */
export function bestSnr(paths: readonly MessagePath[] | null | undefined): number | null {
  let best: number | null = null;
  for (const p of paths ?? []) {
    if (typeof p.snr === 'number' && Number.isFinite(p.snr) && (best === null || p.snr > best)) {
      best = p.snr;
    }
  }
  return best;
}

function dbWords(snr: number): string {
  return `${Number.isInteger(snr) ? snr : snr.toFixed(1)} dB`;
}

/** "6 dB" for one route, "best 6 dB" for several (1.2.0). */
function snrPart(paths: readonly MessagePath[] | null | undefined): string | null {
  const snr = bestSnr(paths);
  if (snr === null) return null;
  const counted = (paths ?? []).filter((p) => typeof p.snr === 'number').length;
  return counted > 1 ? `best ${dbWords(snr)}` : dbWords(snr);
}

/** The same for screen readers: "SNR 6 dB", "best SNR 6 dB". */
function snrDetail(short: string): string {
  return short.startsWith('best ') ? `best SNR ${short.slice(5)}` : `SNR ${short}`;
}

function hopWords(hops: number): string {
  return hops === 0 ? 'Direct' : plural(hops, 'hop', 'hops');
}

/**
 * How an incoming message reached us: the shortest route, and how many routes
 * when it came in more than once. Null when no route is known.
 */
export function receivedLabel(
  paths: readonly MessagePath[] | null | undefined,
  hopWidth?: string | null
): DeliveryLabel | null {
  if (!paths || paths.length === 0) return null;
  const hops = paths.map((p) => getHopCount(p.path, p.path_len)).sort((a, b) => a - b);
  let text = hopWords(hops[0]);
  if (hops.length > 1) text += ` · ${hops.length} routes`;
  const snr = snrPart(paths);
  if (snr) text += ` · ${snr}`;
  if (hopWidth) text += ` · ${hopWidth}`;
  let detail =
    hops.length > 1
      ? `Heard ${hops.length} times, ${hops.map(hopWords).join(', ').toLowerCase()}`
      : hops[0] === 0
        ? 'Heard directly, no repeaters'
        : `Came in over ${plural(hops[0], 'hop', 'hops')}`;
  if (snr) detail += `, ${snrDetail(snr)}`;
  return { text, detail: hopWidth ? `${detail}, ${hopWidth} per hop` : detail, tone: 'none' };
}

/**
 * Where one of our sends stands. A direct message is "Delivered" once the other
 * side confirms; a channel message counts the repeats we heard ("2 echoes"),
 * plus how often the mesh analyzer saw it ("2 echoes · mesh 33", or "mesh 33").
 * 1.2.0: with the echoes' signal known, "2 echoes · best 6 dB".
 */
export function sentLabel(
  msg: Pick<Message, 'type' | 'acked'> & { paths?: Message['paths'] },
  mesh?: MeshInfo
): DeliveryLabel {
  if (msg.type === 'PRIV') {
    return msg.acked > 0
      ? { text: 'Delivered', detail: 'Delivered, confirmed by the other side', tone: 'ok' }
      : { text: 'Sent', detail: 'Sent, waiting for the other side to confirm', tone: 'wait' };
  }
  const seen = meshCount(mesh);
  const meshPart = seen > 0 && mesh && mesh !== 'loading' ? { count: seen, url: mesh.url } : null;
  const meshWords = meshPart ? `the mesh analyzer saw it ${plural(seen, 'time', 'times')}` : '';
  if (msg.acked > 0) {
    const echoes = plural(msg.acked, 'echo', 'echoes');
    const snr = snrPart(msg.paths);
    const base = snr ? `${echoes} · ${snr}` : echoes;
    const heard = snr ? `${echoes} heard, ${snrDetail(snr)}` : `${echoes} heard`;
    if (meshPart) {
      return {
        text: `${base} · mesh ${seen}`,
        detail: `${heard}; ${meshWords}`,
        tone: 'ok',
        base,
        mesh: meshPart,
      };
    }
    return { text: base, detail: `${heard}: repeaters passed it on`, tone: 'ok' };
  }
  if (meshPart) {
    return {
      text: `mesh ${seen}`,
      detail: `No echo heard here, but ${meshWords}`,
      tone: 'ok',
      base: null,
      mesh: meshPart,
    };
  }
  return { text: 'Not heard yet', detail: 'No repeater has passed it on yet', tone: 'wait' };
}

/**
 * True when an unanswered channel send has waited long enough to offer Resend.
 * With analyzer lookups (`mesh` a record), only once the last check is done and
 * neither an echo nor the mesh analyzer heard it; never while that is unknown.
 */
export function offersResend(
  msg: Pick<Message, 'type' | 'outgoing' | 'acked' | 'sender_timestamp' | 'received_at'>,
  nowSeconds: number,
  mesh?: MeshInfo
): boolean {
  if (!msg.outgoing || msg.type !== 'CHAN' || msg.acked > 0) return false;
  if (!meshAllowsResend(mesh)) return false;
  const sentAt = msg.sender_timestamp ?? msg.received_at;
  return nowSeconds - sentAt >= RESEND_HINT_AFTER_SECONDS;
}

function dayKey(seconds: number): string {
  const d = new Date(seconds * 1000);
  return `${d.getFullYear()}-${d.getMonth()}-${d.getDate()}`;
}

/** True when two times fall on different local days. */
export function isNewDay(prevSeconds: number | null | undefined, seconds: number): boolean {
  return prevSeconds == null || dayKey(prevSeconds) !== dayKey(seconds);
}

/** "Today", "Yesterday", a weekday within the week, else "Mon, Dec 14" (plus the year if not this one). */
export function dayLabel(seconds: number, now: Date = new Date()): string {
  const d = new Date(seconds * 1000);
  const startOf = (x: Date) => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime();
  const days = Math.round((startOf(now) - startOf(d)) / 86_400_000);
  if (days === 0) return 'Today';
  if (days === 1) return 'Yesterday';
  if (days > 1 && days < 7) return d.toLocaleDateString('en-US', { weekday: 'long' });
  return d.toLocaleDateString('en-US', {
    weekday: 'short',
    month: 'short',
    day: 'numeric',
    ...(d.getFullYear() !== now.getFullYear() ? { year: 'numeric' } : {}),
  });
}

/**
 * A message starts a new group when the sender changes, the day changes, or
 * it came more than ten minutes after the one before.
 */
export function startsGroup(
  prev: Pick<Message, 'received_at'> | null | undefined,
  msg: Pick<Message, 'received_at'>,
  sameSender: boolean
): boolean {
  if (!prev || !sameSender) return true;
  if (isNewDay(prev.received_at, msg.received_at)) return true;
  return msg.received_at - prev.received_at > GROUP_GAP_SECONDS;
}

/** Hour and minute only ("14:05"); the day separator carries the date. */
export function clockTime(seconds: number): string {
  return new Date(seconds * 1000).toLocaleTimeString([], {
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
  });
}
