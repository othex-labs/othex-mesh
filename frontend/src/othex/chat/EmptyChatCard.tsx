// Othex: what an empty chat shows. A short summary instead of a bare "No
// messages yet": what this conversation is, whether a radio can send, and mute.

import { BellOff, Hash, Radio } from 'lucide-react';

import { ContactAvatar } from '../../components/ContactAvatar';
import type { Channel, Contact } from '../../types';
import { CONTACT_TYPE_REPEATER, CONTACT_TYPE_ROOM } from '../../types';
import { isPublicChannelKey } from '../../utils/publicChannel';
import { formatTime } from '../../utils/messageParser';

/** One plain line on what the conversation is. */
export function aboutConversation(
  type: 'channel' | 'contact',
  id: string,
  channel: Pick<Channel, 'is_hashtag'> | null | undefined,
  contact: Pick<Contact, 'name' | 'type' | 'last_seen'> | null | undefined
): string {
  if (type === 'channel') {
    if (isPublicChannelKey(id)) return 'The open channel every radio hears by default.';
    if (channel?.is_hashtag) {
      return 'A hashtag channel. Anyone who knows the name can read and post.';
    }
    return 'A private channel. Only radios with its key can read it.';
  }
  if (contact?.type === CONTACT_TYPE_ROOM) {
    return 'A room server. Log in to read and post.';
  }
  if (contact?.type === CONTACT_TYPE_REPEATER) {
    return 'A repeater. It relays messages for others.';
  }
  const who = contact?.name || 'this contact';
  return `Direct messages with ${who}. Only the two of you can read them.`;
}

export function EmptyChatCard({
  type,
  id,
  name,
  channel,
  contact,
  sendBlockedReason,
  onUnmute,
}: {
  type: 'channel' | 'contact';
  id: string;
  name: string;
  channel?: Channel | null;
  contact?: Contact | null;
  /** Why Send waits right now, or null when a radio is ready. */
  sendBlockedReason: string | null;
  onUnmute?: () => void;
}) {
  const muted = type === 'channel' && !!channel?.muted;
  return (
    <div className="flex flex-1 items-start justify-center overflow-y-auto px-4 py-8">
      <section
        className="flex w-full max-w-md flex-col gap-4 rounded-othex bg-surface-1 p-5"
        aria-label="About this chat"
        data-testid="empty-chat-card"
      >
        <div className="flex items-center gap-3">
          {type === 'contact' ? (
            <ContactAvatar name={name} publicKey={id} size={44} contactType={contact?.type} />
          ) : (
            <span
              aria-hidden="true"
              className="flex h-11 w-11 flex-shrink-0 items-center justify-center rounded-full bg-surface-2 text-muted-foreground"
            >
              <Hash className="h-5 w-5" />
            </span>
          )}
          <div className="flex min-w-0 flex-col">
            <span className="truncate text-base text-foreground">{name}</span>
            <span className="text-sm text-muted-foreground">No messages yet</span>
          </div>
        </div>
        <p className="text-sm text-muted-foreground">
          {aboutConversation(type, id, channel, contact)}
          {type === 'contact' && contact?.last_seen
            ? ` Last heard ${formatTime(contact.last_seen)}.`
            : ''}
        </p>
        <div className="flex items-start gap-3 text-sm">
          <Radio
            className={
              sendBlockedReason
                ? 'mt-0.5 h-4 w-4 flex-shrink-0 text-muted-foreground'
                : 'mt-0.5 h-4 w-4 flex-shrink-0 text-[hsl(var(--accent-teal))]'
            }
            aria-hidden="true"
          />
          <span className="text-muted-foreground">
            {sendBlockedReason ?? 'A radio is ready. Write below to send the first message.'}
          </span>
        </div>
        {muted && (
          <div className="flex items-center gap-3 text-sm">
            <BellOff className="h-4 w-4 flex-shrink-0 text-muted-foreground" aria-hidden="true" />
            <span className="flex-1 text-muted-foreground">
              Muted: no unread counts or alerts here.
            </span>
            {onUnmute && (
              <button
                type="button"
                onClick={onUnmute}
                className="h-11 rounded-othex px-3 text-sm text-[hsl(var(--accent-teal))] hover:bg-surface-2 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
              >
                Unmute
              </button>
            )}
          </div>
        )}
      </section>
    </div>
  );
}
