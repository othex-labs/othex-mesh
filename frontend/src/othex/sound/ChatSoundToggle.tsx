// Othex: speaker button in the chat header: sound on or off for this
// conversation, on this device. It also quiets this device's alerts for it.

import { Volume2, VolumeX } from 'lucide-react';

import { cn } from '../../lib/utils';
import type { Conversation } from '../../types';
import { setSoundMuted, useSoundPrefs } from './prefs';

export function soundStateKey(conversation: Conversation): string | null {
  if (conversation.type === 'contact') return `contact-${conversation.id}`;
  if (conversation.type === 'channel') return `channel-${conversation.id}`;
  return null;
}

export function ChatSoundToggle({ conversation }: { conversation: Conversation }) {
  const prefs = useSoundPrefs();
  const key = soundStateKey(conversation);
  if (!key) return null;
  const muted = prefs.muted.includes(key);
  const Icon = muted ? VolumeX : Volume2;
  return (
    <button
      type="button"
      className="-my-2.5 inline-flex h-11 w-11 shrink-0 items-center justify-center rounded transition-colors hover:bg-accent focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring md:my-0 md:h-7 md:w-7"
      onClick={() => setSoundMuted(key, !muted)}
      title={muted ? 'Sound off here. Tap to turn it on.' : 'Sound on here. Tap to turn it off.'}
      aria-label="Quiet this conversation"
      aria-pressed={muted}
      data-testid="othex-chat-sound"
    >
      <Icon
        className={cn(
          'h-4 w-4',
          muted || !prefs.enabled ? 'text-muted-foreground' : 'text-primary'
        )}
        aria-hidden="true"
      />
    </button>
  );
}
