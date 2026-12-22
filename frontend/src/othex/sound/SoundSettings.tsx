// Othex: Settings > Sounds and alerts (kept on this device).

import { useState } from 'react';
import { BellRing, Volume2, VolumeX } from 'lucide-react';

import { Button } from '../../components/ui/button';
import { toast } from '../../components/ui/sonner';
import { usePush } from '../../contexts/PushSubscriptionContext';
import { cn } from '../../lib/utils';
import type { Channel, Contact } from '../../types';
import { getContactDisplayName } from '../../utils/pubkey';
import { playTestChime, soundUnlocked } from './chime';
import { setSoundMuted, setSoundPrefs, useSoundPrefs, type SoundMode } from './prefs';
import { sendTestAlert, useDeviceEndpoint, useRulesSyncState } from './pushSync';

const ROW = 'flex min-h-[44px] items-center gap-3 rounded-md px-2 py-2 hover:bg-muted/40';
const HEADING = 'text-sm font-normal text-foreground';
const NOTE = 'text-xs leading-snug text-muted-foreground';

export function conversationName(
  stateKey: string,
  contacts: Contact[],
  channels: Channel[]
): string {
  if (stateKey.startsWith('contact-')) {
    const key = stateKey.slice('contact-'.length);
    const contact = contacts.find((c) => c.public_key === key);
    return contact ? getContactDisplayName(contact.name, contact.public_key) : key.slice(0, 12);
  }
  if (stateKey.startsWith('channel-')) {
    const key = stateKey.slice('channel-'.length);
    const channel = channels.find((c) => c.key === key);
    if (channel?.name) return channel.name.startsWith('#') ? channel.name : `#${channel.name}`;
    return `#${key.slice(0, 12)}`;
  }
  return stateKey;
}

const MODES: { value: SoundMode; label: string; note: string }[] = [
  { value: 'all', label: 'Every new message', note: 'Channels, rooms, direct messages' },
  {
    value: 'important',
    label: 'Direct messages and mentions only',
    note: 'A channel message sounds only when it mentions your name',
  },
];

function notificationPermission(): NotificationPermission | 'unsupported' {
  return typeof Notification === 'undefined' ? 'unsupported' : Notification.permission;
}

function InAppSound() {
  const prefs = useSoundPrefs();
  const [unlocked, setUnlocked] = useState(soundUnlocked);
  const volumePct = Math.round(prefs.volume * 100);

  const test = async (kind: 'normal' | 'important') => {
    const played = await playTestChime(kind, Math.max(prefs.volume, 0.05));
    setUnlocked(soundUnlocked());
    if (!played) toast.error('This browser did not play the sound.');
  };

  return (
    <div className="space-y-2">
      <h4 className={HEADING}>Sound in the app</h4>
      <label className={cn(ROW, 'cursor-pointer')}>
        <input
          type="checkbox"
          className="h-5 w-5 shrink-0 accent-[hsl(var(--primary))]"
          checked={prefs.enabled}
          onChange={(e) => setSoundPrefs({ enabled: e.target.checked })}
        />
        <span className="min-w-0">
          <span className="block text-sm text-foreground">Play a sound for new messages</span>
          <span className={cn(NOTE, 'block')}>
            Direct messages and mentions of your name get a brighter two-note sound.
          </span>
        </span>
      </label>

      <fieldset className="space-y-1" disabled={!prefs.enabled}>
        <legend className={cn(NOTE, 'px-2 pb-1')}>Which messages make a sound</legend>
        {MODES.map((m) => (
          <label
            key={m.value}
            className={cn(ROW, 'cursor-pointer', !prefs.enabled && 'cursor-default opacity-60')}
          >
            <input
              type="radio"
              name="othex-sound-mode"
              className="h-5 w-5 shrink-0 accent-[hsl(var(--primary))]"
              checked={prefs.mode === m.value}
              onChange={() => setSoundPrefs({ mode: m.value })}
            />
            <span className="min-w-0">
              <span className="block text-sm text-foreground">{m.label}</span>
              <span className={cn(NOTE, 'block')}>{m.note}</span>
            </span>
          </label>
        ))}
      </fieldset>

      <div className={cn('space-y-1 px-2', !prefs.enabled && 'opacity-60')}>
        <label htmlFor="othex-sound-volume" className={cn(NOTE, 'flex justify-between')}>
          <span>Volume</span>
          <span aria-hidden="true">{volumePct}%</span>
        </label>
        <div className="flex min-h-[44px] items-center gap-3">
          <VolumeX className="h-4 w-4 shrink-0 text-muted-foreground" aria-hidden="true" />
          <input
            id="othex-sound-volume"
            type="range"
            min={0}
            max={100}
            step={5}
            value={volumePct}
            disabled={!prefs.enabled}
            onChange={(e) => setSoundPrefs({ volume: Number(e.target.value) / 100 })}
            className="h-11 w-full min-w-0 accent-[hsl(var(--primary))]"
          />
          <Volume2 className="h-4 w-4 shrink-0 text-muted-foreground" aria-hidden="true" />
        </div>
      </div>

      <div className="flex flex-wrap gap-2 px-2">
        <Button className="min-h-[44px] font-normal" onClick={() => void test('normal')}>
          Test sound
        </Button>
        <Button className="min-h-[44px] font-normal" onClick={() => void test('important')}>
          Test DM sound
        </Button>
      </div>
      {!unlocked && prefs.enabled && (
        <p className={cn(NOTE, 'px-2')}>
          Browsers allow sound only after a tap or key press in the app. Sound starts with your
          first tap after the app opens.
        </p>
      )}
    </div>
  );
}

function FavoriteWatchToggle() {
  const prefs = useSoundPrefs();
  return (
    <label className={cn(ROW, 'cursor-pointer px-0')}>
      <input
        type="checkbox"
        className="h-5 w-5 shrink-0 accent-[hsl(var(--primary))]"
        checked={prefs.nodeAlerts}
        onChange={(e) => setSoundPrefs({ nodeAlerts: e.target.checked })}
      />
      <span className="min-w-0">
        <span className="block text-sm text-foreground">Favorite goes quiet or comes back</span>
        <span className={cn(NOTE, 'block')}>
          A notification on this device when a favorite node stops being heard, and when it is heard
          again.
        </span>
      </span>
    </label>
  );
}

function ClosedAppAlerts() {
  const push = usePush();
  const endpoint = useDeviceEndpoint();
  const sync = useRulesSyncState();
  const [busy, setBusy] = useState(false);
  const permission = notificationPermission();

  const turnOn = async () => {
    setBusy(true);
    try {
      const id = await push.subscribe();
      if (id) toast.success('Alerts are on for this device.');
    } finally {
      setBusy(false);
    }
  };

  const turnOff = async () => {
    setBusy(true);
    try {
      await push.unsubscribe();
      toast.success('Alerts are off for this device.');
    } finally {
      setBusy(false);
    }
  };

  const test = async () => {
    if (!endpoint) return;
    setBusy(true);
    try {
      await sendTestAlert(endpoint);
      toast.success('Test alert sent. It shows in a few seconds.');
    } catch (err) {
      toast.error(err instanceof Error ? err.message : 'The test alert could not be sent.');
    } finally {
      setBusy(false);
    }
  };

  let body;
  if (!push.isSupported) {
    body = (
      <p className={NOTE}>
        This browser cannot show alerts while the app is closed. It needs the app opened from its
        secure (https) address, in a current browser.
      </p>
    );
  } else if (permission === 'denied') {
    body = (
      <p className={NOTE}>
        Notifications are blocked for this site. Allow them in the browser&apos;s site settings (the
        icon left of the address), then come back here.
      </p>
    );
  } else if (endpoint) {
    body = (
      <>
        <p className="flex items-center gap-2 text-sm text-foreground">
          <BellRing className="h-4 w-4 text-primary" aria-hidden="true" />
          On for this device
        </p>
        <p className={NOTE}>
          While the app is closed or in the background, new messages show as notifications with this
          device&apos;s notification sound. They follow the same choice of messages and the same
          muted conversations as the sound in the app.
        </p>
        <FavoriteWatchToggle />
        {sync.error && (
          <p className="text-xs leading-snug text-warning" role="status">
            Not saved yet: {sync.error}
          </p>
        )}
        <div className="flex flex-wrap gap-2">
          <Button className="min-h-[44px] font-normal" disabled={busy} onClick={() => void test()}>
            Send test alert
          </Button>
          <Button
            variant="secondary"
            className="min-h-[44px] font-normal"
            disabled={busy}
            onClick={() => void turnOff()}
          >
            Turn off
          </Button>
        </div>
      </>
    );
  } else {
    body = (
      <>
        <p className={NOTE}>
          Get a notification with sound for new messages while the app is closed or the screen is
          off. The browser asks once to allow notifications.
        </p>
        <Button
          className="min-h-[44px] font-normal"
          disabled={busy || push.loading}
          onClick={() => void turnOn()}
        >
          Turn on alerts for this device
        </Button>
      </>
    );
  }

  return (
    <div className="space-y-2 px-2">
      <h4 className={HEADING}>Alerts when the app is closed</h4>
      {body}
    </div>
  );
}

function MutedList({ contacts, channels }: { contacts: Contact[]; channels: Channel[] }) {
  const prefs = useSoundPrefs();
  return (
    <div className="space-y-2">
      <h4 className={cn(HEADING, 'px-2')}>Quiet conversations</h4>
      {prefs.muted.length === 0 ? (
        <p className={cn(NOTE, 'px-2')}>
          None. The speaker button at the top of a conversation makes it quiet on this device.
        </p>
      ) : (
        <ul className="space-y-1">
          {prefs.muted.map((key) => (
            <li key={key} className={cn(ROW, 'justify-between')}>
              <span className="flex min-w-0 items-center gap-2 text-sm text-foreground">
                <VolumeX className="h-4 w-4 shrink-0 text-muted-foreground" aria-hidden="true" />
                <span className="truncate">{conversationName(key, contacts, channels)}</span>
              </span>
              <Button
                variant="secondary"
                className="min-h-[44px] shrink-0 font-normal"
                onClick={() => setSoundMuted(key, false)}
              >
                Sound on
              </Button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

export function SoundSettings({
  contacts,
  channels,
  className,
}: {
  contacts?: Contact[];
  channels?: Channel[];
  className?: string;
}) {
  return (
    <div className={className}>
      <p className={cn(NOTE, 'px-2')}>These settings are kept on this device only.</p>
      <InAppSound />
      <ClosedAppAlerts />
      <MutedList contacts={contacts ?? []} channels={channels ?? []} />
    </div>
  );
}
