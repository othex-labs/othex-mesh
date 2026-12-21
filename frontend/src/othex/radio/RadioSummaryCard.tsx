import type { HealthStatus, RadioConfig } from '../../types';
import { StatTile, type Tone } from '../ui';
import type { RadioSummary } from './radioApi';
import {
  ago,
  batteryPercent,
  batteryText,
  driftText,
  frequencyText,
  linkLine,
  uptimeText,
} from './radioFacts';

function fraction(used: number | null | undefined, total: number | null | undefined): string {
  if (used == null && total == null) return 'Not read yet';
  return `${used ?? '?'} of ${total ?? '?'}`;
}

/**
 * Othex: the Radio controls summary, first on the page. Reads only: config,
 * health and /othex/radio/summary (battery and clock, cached on the server).
 */
export function RadioSummaryCard({
  config,
  health,
  summary,
  radioName,
}: {
  config: RadioConfig | null;
  health: HealthStatus | null;
  summary: RadioSummary | null;
  radioName: string;
}) {
  const info = health?.radio_device_info;
  const stats = health?.radio_stats;
  const state = health?.radio_state ?? (health?.radio_connected ? 'connected' : 'disconnected');
  const battery = summary?.battery_mv ?? stats?.battery_mv ?? null;
  const pct = batteryPercent(battery);
  const batteryTone: Tone | undefined = pct == null ? undefined : pct < 20 ? 'warn' : 'ok';
  const firmware = [info?.firmware_version, info?.firmware_build].filter(Boolean).join(' · ');
  const drift = summary?.clock?.drift_secs ?? null;
  const linkTone: Tone =
    state === 'connected' ? 'ok' : state === 'paused' || state === 'disconnected' ? 'off' : 'warn';
  const lastAdvert = summary?.last_advert_time ?? null;
  return (
    <section aria-label="Radio summary" data-testid="othex-radio-summary" className="space-y-2">
      <div className="rounded-[10px] bg-card px-4 py-3">
        <p className="truncate text-lg text-foreground">{radioName}</p>
        <p className="truncate text-sm text-muted-foreground">
          {[info?.model, firmware].filter(Boolean).join(' · ') || 'Model not read yet'}
        </p>
      </div>
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-3 lg:grid-cols-4">
        <StatTile
          label="Link"
          tone={linkTone}
          value={linkLine(state, summary?.connection)}
          hint={health?.connection_info ?? undefined}
        />
        <StatTile
          label="Frequency"
          value={config ? `${config.radio.freq} MHz` : '—'}
          hint={config ? frequencyText(config.radio).split(' · ')[1] : undefined}
        />
        <StatTile
          label="TX power"
          value={config ? `${config.tx_power} dBm` : '—'}
          hint={config ? `max ${config.max_tx_power} dBm` : undefined}
        />
        <StatTile
          label="Battery"
          tone={batteryTone}
          value={pct == null ? '—' : `${pct}%`}
          hint={battery ? batteryText(battery).split(' · ')[1] : 'Not read yet'}
        />
        <StatTile label="Uptime" value={uptimeText(stats?.uptime_secs)} />
        <StatTile
          label="Noise floor"
          value={stats?.noise_floor != null ? `${stats.noise_floor} dBm` : '—'}
        />
        <StatTile
          label="TX queue"
          value={stats?.queue_len != null ? String(stats.queue_len) : '—'}
          hint={stats?.errors ? `${stats.errors} errors` : undefined}
        />
        <StatTile
          label="Channel slots"
          value={fraction(summary?.slots.used, summary?.slots.total ?? info?.max_channels)}
          hint="used"
        />
        <StatTile
          label="Contacts on radio"
          value={fraction(summary?.contacts.used, summary?.contacts.max ?? info?.max_contacts)}
          hint="used"
        />
        <StatTile
          label="Last advert"
          value={lastAdvert ? ago(lastAdvert) : 'None yet'}
          hint={lastAdvert ? undefined : 'from this app'}
        />
        <StatTile
          label="Clock"
          tone={drift != null && Math.abs(drift) >= 60 ? 'warn' : undefined}
          value={driftText(drift)}
          hint="read only"
        />
      </div>
    </section>
  );
}
