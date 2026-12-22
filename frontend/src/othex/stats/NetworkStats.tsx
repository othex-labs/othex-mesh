import { StatTile, TILE_GRID_3 } from '../ui';
import { TimeAxis } from '../TrafficCharts';
import { dayLabel, dayTs } from './NodeStats';
import { deliveryPercent, hopCount, type DeliverySummary, type NetworkDelivery } from './api';

/**
 * Othex 1.2.0: direct-message delivery for the Network page. Counts DMs sent
 * from this server; a DM younger than two minutes is still "waiting".
 */

function plural(n: number, word: string): string {
  return `${n.toLocaleString()} ${word}${n === 1 ? '' : 's'}`;
}

/** Closed summary: "92% delivered · 23 of 25 confirmed · 30 days". */
export function deliverySummary(d: NetworkDelivery | null | undefined): string {
  if (!d) return 'How many direct messages were confirmed';
  if (!d.sent && !d.pending) return `No direct messages sent in ${d.days} days`;
  const parts = [];
  if (d.sent) parts.push(`${deliveryPercent(d)} delivered`, `${d.acked} of ${d.sent} confirmed`);
  if (d.pending) parts.push(`${d.pending} waiting`);
  parts.push(`${d.days} days`);
  return parts.join(' · ');
}

function replyText(d: DeliverySummary): string | null {
  if (d.rtt_p50_ms == null) return null;
  return `reply ${(d.rtt_p50_ms / 1000).toFixed(1)} s`;
}

/** YYYY-MM-DD for a local date. */
function dayKey(t: Date): string {
  const m = String(t.getMonth() + 1).padStart(2, '0');
  const d = String(t.getDate()).padStart(2, '0');
  return `${t.getFullYear()}-${m}-${d}`;
}

export interface DeliveryDay {
  day: string;
  sent: number;
  acked: number;
  /** null: nothing sent that day (not the same as 0%). */
  rate: number | null;
}

/**
 * The last `count` days, with quiet days filled in. The server keys days on its
 * own clock, so the run ends on its newest day when that is later than today here
 * (a browser west of the server), and that day never drops off.
 */
export function deliveryDays(
  data: NetworkDelivery,
  count = Math.min(30, data.days),
  today = new Date()
): DeliveryDay[] {
  const byDay = new Map(data.daily.map((d) => [d.day, d]));
  const newest = data.daily.reduce(
    (max, d) => (/^\d{4}-\d{2}-\d{2}$/.test(d.day) && d.day > max ? d.day : max),
    dayKey(today)
  );
  const [y, m, dd] = newest.split('-').map(Number);
  const out: DeliveryDay[] = [];
  for (let i = count - 1; i >= 0; i -= 1) {
    const t = new Date(y, m - 1, dd - i, 12);
    const key = dayKey(t);
    const d = byDay.get(key);
    out.push(
      d && d.sent
        ? { day: key, sent: d.sent, acked: d.acked, rate: d.rate }
        : { day: key, sent: 0, acked: 0, rate: null }
    );
  }
  return out;
}

const W = 600;
const H = 80;

function DeliveryDaily({ days }: { days: DeliveryDay[] }) {
  const active = days.filter((d) => d.rate != null);
  if (active.length === 0) return null;
  const bw = W / days.length;
  return (
    <figure className="space-y-1" data-testid="othex-delivery-daily">
      <figcaption className="text-xs text-muted-foreground">
        Delivered per day · {days.length} days · gaps: nothing sent
      </figcaption>
      <svg
        viewBox={`0 0 ${W} ${H}`}
        preserveAspectRatio="none"
        className="h-20 w-full"
        role="img"
        aria-label={`Share delivered per day over ${days.length} days; messages sent on ${active.length} of them.`}
      >
        {days.map((d, i) => {
          const x = i * bw + 0.5;
          const w = Math.max(1, bw - 1);
          if (d.rate == null) {
            return (
              <rect
                key={d.day}
                data-missing="true"
                x={x}
                y={H - 1}
                width={w}
                height={1}
                fill="hsl(var(--ox-tone-off))"
                opacity={0.5}
              />
            );
          }
          // A 0% day still shows a short warn bar so it reads apart from "nothing sent".
          const h = Math.max(3, d.rate * (H - 4));
          return (
            <rect
              key={d.day}
              x={x}
              y={H - h}
              width={w}
              height={h}
              rx={1}
              fill={d.rate >= 0.8 ? 'hsl(var(--ox-tone-ok))' : 'hsl(var(--ox-tone-warn))'}
              opacity={0.8}
            >
              <title>{`${d.day}: ${d.acked} of ${d.sent} delivered`}</title>
            </rect>
          );
        })}
      </svg>
      <TimeAxis
        from={dayTs(days[0].day)}
        to={dayTs(days[days.length - 1].day)}
        label={dayLabel}
        latest="Today"
      />
    </figure>
  );
}

/** Inside the DM delivery section: three tiles, by route length, per day. */
export function DeliveryPanel({ data, today }: { data: NetworkDelivery; today?: Date }) {
  const unconfirmed = Math.max(0, data.sent - data.acked);
  const reply = replyText(data);
  const rows = data.by_hops.filter((r) => r.sent || r.pending);
  return (
    <div className="space-y-4" data-testid="othex-delivery">
      <div className={TILE_GRID_3}>
        <StatTile
          label="Delivered"
          value={data.acked.toLocaleString()}
          tone={data.rate == null ? undefined : data.rate >= 0.8 ? 'ok' : 'warn'}
          hint={data.sent ? `${deliveryPercent(data)} of ${data.sent}` : 'none sent yet'}
        />
        <StatTile
          label="Waiting"
          value={data.pending.toLocaleString()}
          hint="sent in the last 2 min"
        />
        <StatTile
          label="Unconfirmed"
          value={unconfirmed.toLocaleString()}
          hint="no confirmation heard"
        />
      </div>
      {reply || data.attempts_avg != null ? (
        <p className="text-sm text-muted-foreground">
          {[
            reply ? `Median ${reply}` : null,
            data.attempts_avg != null ? `${data.attempts_avg} tries per message` : null,
          ]
            .filter(Boolean)
            .join(' · ')}
        </p>
      ) : null}
      {rows.length > 0 && (
        <div className="space-y-1">
          <h3 className="text-sm font-normal text-foreground">By route length</h3>
          <table className="w-full table-fixed text-sm">
            <thead>
              <tr className="text-xs text-muted-foreground">
                <th scope="col" className="py-1 text-left font-normal">
                  Route
                </th>
                <th scope="col" className="w-[24%] py-1 text-right font-normal">
                  Delivered
                </th>
                <th scope="col" className="w-[26%] py-1 text-right font-normal">
                  Confirmed
                </th>
                <th scope="col" className="w-[24%] py-1 text-right font-normal">
                  Reply
                </th>
              </tr>
            </thead>
            <tbody className="tabular-nums">
              {rows.map((r) => (
                <tr key={String(r.hops)}>
                  <th scope="row" className="py-1 text-left font-normal text-muted-foreground">
                    {r.hops == null ? 'Unknown' : hopCount(r.hops)}
                  </th>
                  <td className="py-1 text-right text-foreground">{deliveryPercent(r)}</td>
                  <td className="py-1 text-right text-foreground">
                    {r.acked} of {r.sent}
                  </td>
                  <td className="py-1 text-right text-muted-foreground">
                    {r.rtt_p50_ms == null ? '—' : `${(r.rtt_p50_ms / 1000).toFixed(1)} s`}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <DeliveryDaily days={deliveryDays(data, Math.min(30, data.days), today)} />
      <p className="text-xs text-muted-foreground">
        Last {plural(data.days, 'day')} of direct messages sent from this server. A message counts
        as delivered when its confirmation came back.
      </p>
    </div>
  );
}
