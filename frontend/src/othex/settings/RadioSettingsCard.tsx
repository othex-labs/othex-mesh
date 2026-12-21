import { useMemo, useState } from 'react';
import { ArrowRight } from 'lucide-react';

import type { HealthStatus } from '../../types';
import { toast } from '../../components/ui/sonner';
import { NOT_SENT_MESSAGE } from '../ConfirmDialog';
import { navigateOthex } from '../nav';
import { ToneDot, type Tone } from '../ui';
import { cn } from '@/lib/utils';

export const RADIO_MOVED_TEXT = 'Radio controls are on the Radio page';

interface RadioSettingsCardProps {
  health: HealthStatus | null;
  onDisconnect: () => Promise<void>;
  onReconnect: () => Promise<void>;
  className?: string;
}

function radioStateOf(health: HealthStatus | null) {
  return health?.radio_state ?? (health?.radio_initializing ? 'initializing' : 'disconnected');
}

/**
 * Othex: Settings > Radio. The radio's own settings live on the Radio page;
 * this keeps only the connection (pause and resume) and points there.
 */
export function RadioSettingsCard({
  health,
  onDisconnect,
  onReconnect,
  className,
}: RadioSettingsCardProps) {
  const [busy, setBusy] = useState(false);
  const radioState = radioStateOf(health);
  const info = health?.connection_info;

  const actionLabel =
    radioState === 'paused'
      ? 'Reconnect'
      : radioState === 'connected' || radioState === 'initializing'
        ? 'Disconnect'
        : 'Stop Trying';

  const statusLabel =
    radioState === 'connected'
      ? info || 'Connected'
      : radioState === 'initializing'
        ? `Initializing ${info || 'radio'}`
        : radioState === 'connecting'
          ? `Attempting to connect${info ? ` to ${info}` : ''}`
          : radioState === 'paused'
            ? `Connection paused${info ? ` (${info})` : ''}`
            : 'Not connected';

  const tone: Tone =
    radioState === 'connected'
      ? 'ok'
      : radioState === 'initializing' || radioState === 'connecting'
        ? 'warn'
        : 'off';

  const deviceInfoLabel = useMemo(() => {
    const d = health?.radio_device_info;
    if (!d) return null;
    const model = d.model?.trim() || null;
    const firmware = [d.firmware_build?.trim(), d.firmware_version?.trim()].filter(
      (v): v is string => Boolean(v)
    );
    const capacity = [
      typeof d.max_contacts === 'number' ? `${d.max_contacts} contacts` : null,
      typeof d.max_channels === 'number' ? `${d.max_channels} channels` : null,
    ].filter((v): v is string => v !== null);
    if (!model && firmware.length === 0 && capacity.length === 0) return null;
    let label = model ?? 'Radio';
    if (firmware.length > 0) label += ` running ${firmware.join('/')}`;
    if (capacity.length > 0) label += ` (max: ${capacity.join(', ')})`;
    return label;
  }, [health?.radio_device_info]);

  const runConnectionAction = async () => {
    setBusy(true);
    try {
      if (radioState === 'paused') {
        await onReconnect();
        toast.success('Reconnect requested');
      } else {
        await onDisconnect();
        toast.success('Radio connection paused');
      }
    } catch (err) {
      if (err instanceof Error && err.message === NOT_SENT_MESSAGE) return; // cancelled
      toast.error('Failed to change radio connection state', {
        description: err instanceof Error ? err.message : 'Check radio connection and try again',
      });
    } finally {
      setBusy(false);
    }
  };

  const filled =
    'inline-flex min-h-[44px] items-center justify-center gap-2 rounded-[10px] bg-primary px-4 text-sm font-medium text-primary-foreground hover:bg-primary/90 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50';

  return (
    <div className={className}>
      <div className="space-y-3 rounded-[12px] bg-card p-4" data-testid="radio-moved-card">
        <p className="text-sm text-foreground">{RADIO_MOVED_TEXT}</p>
        <p className="text-[0.8125rem] text-muted-foreground">
          Name, frequency, keys, adverts and discovery are set there, together with the radio's live
          summary.
        </p>
        <button type="button" className={filled} onClick={() => navigateOthex('radio')}>
          Open Radio controls
          <ArrowRight className="h-4 w-4" aria-hidden="true" />
        </button>
      </div>

      <div className="space-y-3">
        <h3 className="text-base font-medium">Connection</h3>
        <div className="flex items-center gap-2">
          <ToneDot tone={tone} />
          <span className={cn(tone === 'off' && 'text-muted-foreground')}>{statusLabel}</span>
        </div>
        {deviceInfoLabel && <p className="text-sm text-muted-foreground">{deviceInfoLabel}</p>}
        <button
          type="button"
          className={cn(filled, 'w-full')}
          onClick={() => void runConnectionAction()}
          disabled={busy}
        >
          {busy ? `${actionLabel}...` : actionLabel}
        </button>
        <p className="text-[0.8125rem] text-muted-foreground">
          Disconnect pauses automatic reconnect attempts so another device can use the radio.
        </p>
      </div>
    </div>
  );
}
