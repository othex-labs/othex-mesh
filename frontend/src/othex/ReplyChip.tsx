// Othex: the "Reply" chip on incoming messages, and the bridge to the composer.

import type { MouseEvent, Ref } from 'react';
import { Reply } from 'lucide-react';

import { cn } from '@/lib/utils';
import type { MessageInputHandle, ReplyContext } from '../components/MessageInput';

/** The message a reply answers (for the quote above the composer and the bubble). */
export type ReplyTarget = ReplyContext;

/**
 * Start a reply in the composer. With a name, "@[Name] " goes at the start
 * (channels and room servers); with null the composer is only focused (DMs).
 */
export function replyInComposer(
  ref: Ref<MessageInputHandle>,
  name: string | null,
  target?: ReplyTarget
): void {
  const handle = ref && typeof ref === 'object' ? ref.current : null;
  if (!handle) return;
  if (handle.replyTo) handle.replyTo(name, target);
  else if (name) handle.appendText(`@[${name}] `);
  else handle.focus?.();
}

/**
 * Tap target is 44px tall; the visible pill stays 28px inside the message. The box
 * reaches 8px past the line, no further than the bubble's own padding (1.2.0).
 */
export function ReplyChip({
  name,
  onReply,
  className,
}: {
  name: string;
  onReply: (name: string) => void;
  className?: string;
}) {
  const label = `Reply to ${name}`;
  const onClick = (e: MouseEvent) => {
    e.stopPropagation();
    onReply(name);
  };
  return (
    <button
      type="button"
      onClick={onClick}
      title={label}
      aria-label={label}
      data-othex-reply=""
      className={cn(
        'group inline-flex h-11 -my-2 items-center justify-center align-middle rounded-md px-1',
        'focus-visible:outline-none',
        className
      )}
    >
      <span
        className={cn(
          'inline-flex h-7 items-center gap-1 rounded-full bg-muted px-2.5 text-xs font-normal leading-none',
          'text-muted-foreground transition-colors group-hover:bg-accent group-hover:text-accent-foreground',
          'group-focus-visible:ring-2 group-focus-visible:ring-ring'
        )}
      >
        <Reply className="h-3.5 w-3.5 text-primary" aria-hidden="true" />
        Reply
      </span>
    </button>
  );
}
