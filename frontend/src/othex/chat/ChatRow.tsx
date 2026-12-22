// Othex: one conversation in the chat list. Avatar, name and time on the first
// line; the last message (or the unsent draft) on the second, with the unread
// and mention marks. A long press or a right-click opens the row's actions:
// mark read, mute, favorite, delete.

import { useRef, useState, type MouseEvent, type PointerEvent } from 'react';
import { Bell, BellOff, CheckCheck, Hash, Star, Trash2 } from 'lucide-react';

import { cn } from '@/lib/utils';
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetHeader,
  SheetTitle,
} from '../../components/ui/sheet';
import { ContactAvatar } from '../../components/ContactAvatar';
import { CONTACT_TYPE_REPEATER, CONTACT_TYPE_ROOM, type Contact } from '../../types';
import { handleKeyboardActivate } from '../../utils/a11y';
import { parseSenderFromText } from '../../utils/messageParser';
import { SheetRow } from './MessageActions';
import type { ChatPreview } from './previews';
import { useWatchLine, watchLineText } from './watchLine';

/** Hold this long (ms) to open a row's actions. */
export const LONG_PRESS_MS = 500;
const MOVE_SLOP_PX = 10;

/** Today "14:05", then "Yesterday", a weekday within the week, else "Dec 1" (plus the year if not this one). */
export function chatTime(seconds: number, now: Date = new Date()): string {
  const d = new Date(seconds * 1000);
  const startOf = (x: Date) => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime();
  const days = Math.round((startOf(now) - startOf(d)) / 86_400_000);
  if (days <= 0) {
    return d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', hour12: false });
  }
  if (days === 1) return 'Yesterday';
  if (days < 7) return d.toLocaleDateString('en-US', { weekday: 'short' });
  return d.toLocaleDateString('en-US', {
    month: 'short',
    day: 'numeric',
    ...(d.getFullYear() !== now.getFullYear() ? { year: 'numeric' } : {}),
  });
}

export interface PreviewLine {
  kind: 'draft' | 'message';
  text: string;
}

/**
 * The row's second line. An unsent draft wins ("Draft: …"); else the last
 * message: ours as "You: …", a channel message as "Sender: …", a direct one as is.
 */
export function previewLine(
  preview: Pick<ChatPreview, 'type' | 'text' | 'outgoing' | 'sender_name'> | null | undefined,
  draft: string | null | undefined
): PreviewLine | null {
  const flat = (s: string) => s.replace(/\s+/g, ' ').trim();
  if (draft && flat(draft)) return { kind: 'draft', text: flat(draft) };
  if (!preview) return null;
  let body = preview.text;
  let who: string | null = null;
  if (preview.type === 'CHAN') {
    const parsed = parseSenderFromText(body);
    body = parsed.content;
    who = parsed.sender ?? preview.sender_name;
  }
  if (preview.outgoing) who = 'You';
  const text = flat(body);
  if (!text) return null;
  return { kind: 'message', text: who ? `${who}: ${text}` : text };
}

/**
 * Long press (touch, pen or mouse) and right-click both call onLong. The click
 * that ends a long press is swallowed, so the row does not open as well.
 */
export function useLongPress(onLong: (() => void) | undefined) {
  const timer = useRef<number | undefined>(undefined);
  const start = useRef<{ x: number; y: number } | null>(null);
  const fired = useRef(false);
  const cancel = () => {
    window.clearTimeout(timer.current);
    start.current = null;
  };
  if (!onLong) return {};
  return {
    onPointerDown: (e: PointerEvent) => {
      fired.current = false;
      if (e.pointerType === 'mouse' && e.button !== 0) return;
      start.current = { x: e.clientX, y: e.clientY };
      window.clearTimeout(timer.current);
      timer.current = window.setTimeout(() => {
        fired.current = true;
        start.current = null;
        onLong();
      }, LONG_PRESS_MS);
    },
    onPointerMove: (e: PointerEvent) => {
      const s = start.current;
      if (s && Math.hypot(e.clientX - s.x, e.clientY - s.y) > MOVE_SLOP_PX) cancel();
    },
    onPointerUp: cancel,
    onPointerLeave: cancel,
    onPointerCancel: cancel,
    onClickCapture: (e: MouseEvent) => {
      if (!fired.current) return;
      fired.current = false;
      e.preventDefault();
      e.stopPropagation();
    },
    onContextMenu: (e: MouseEvent) => {
      e.preventDefault();
      cancel();
      fired.current = true;
      onLong();
    },
  };
}

export interface ChatRowProps {
  type: 'channel' | 'contact';
  name: string;
  contact?: Contact;
  active: boolean;
  unreadCount: number;
  /** Red rollup style: a mention, or an unread direct message. */
  highlightUnread: boolean;
  isMention: boolean;
  notificationsEnabled: boolean;
  muted?: boolean;
  /** Last message time (seconds), or null. */
  time: number | null;
  preview?: ChatPreview;
  draft?: string | null;
  onSelect: () => void;
  /** Open the row's actions (long press, right-click). */
  onActions?: () => void;
}

function typeHint(contact: Contact | undefined): string | null {
  if (contact?.type === CONTACT_TYPE_REPEATER) return 'Repeater';
  if (contact?.type === CONTACT_TYPE_ROOM) return 'Room server';
  return null;
}

export function ChatRow(props: ChatRowProps) {
  const { contact, unreadCount } = props;
  const press = useLongPress(props.onActions);
  const line = previewLine(props.preview, props.draft);
  const hint = line ? null : typeHint(contact);
  const watch = useWatchLine(contact?.public_key, props.type === 'contact' && !!contact?.favorite);
  return (
    <div
      role="button"
      tabIndex={0}
      aria-current={props.active ? 'page' : undefined}
      onKeyDown={handleKeyboardActivate}
      onClick={props.onSelect}
      data-testid="chat-row"
      {...press}
      className={cn(
        'mx-1.5 flex min-h-[56px] cursor-pointer select-none items-center gap-3 rounded-othex px-2.5 py-2',
        '[-webkit-touch-callout:none] transition-colors hover:bg-surface-3/60',
        'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring',
        props.active && 'bg-surface-3 hover:bg-surface-3',
        unreadCount > 0 && '[&_.name]:font-medium [&_.name]:text-foreground'
      )}
    >
      {props.type === 'contact' && contact ? (
        <ContactAvatar
          name={contact.name}
          publicKey={contact.public_key}
          size={36}
          contactType={contact.type}
        />
      ) : (
        <span
          aria-hidden="true"
          className={cn(
            'flex h-9 w-9 flex-shrink-0 items-center justify-center rounded-full',
            props.active
              ? 'bg-surface-1 text-[hsl(var(--accent-teal))]'
              : 'bg-surface-3 text-muted-foreground'
          )}
        >
          <Hash className="h-4 w-4" />
        </span>
      )}
      <span className="flex min-w-0 flex-1 flex-col gap-0.5">
        <span className="flex items-baseline gap-2">
          <span className="name min-w-0 flex-1 truncate text-[0.9375rem] text-foreground/90">
            {props.name}
          </span>
          {props.time != null && props.time > 0 && (
            <span
              className={cn(
                'flex-shrink-0 text-[0.8125rem]',
                unreadCount > 0 ? 'text-[hsl(var(--accent-teal))]' : 'text-muted-foreground'
              )}
            >
              {chatTime(props.time)}
            </span>
          )}
        </span>
        <span className="flex min-h-[20px] items-center gap-1.5">
          <span
            className="min-w-0 flex-1 truncate text-sm text-muted-foreground"
            data-testid="chat-row-preview"
          >
            {line?.kind === 'draft' && (
              <span className="text-[hsl(var(--accent-teal))]">Draft: </span>
            )}
            {line?.text ?? hint}
          </span>
          {props.muted ? (
            <span aria-label="Channel muted" title="Channel muted">
              <BellOff className="h-3.5 w-3.5 text-muted-foreground" />
            </span>
          ) : (
            <>
              {props.notificationsEnabled && (
                <span aria-label="Notifications enabled" title="Notifications enabled">
                  <Bell className="h-3.5 w-3.5 text-muted-foreground" />
                </span>
              )}
              {props.isMention && unreadCount > 0 && (
                <span
                  className="flex h-5 w-5 items-center justify-center rounded-full bg-[hsl(var(--othex-button))] text-xs text-[hsl(var(--othex-button-foreground))]"
                  aria-label="Mentions you"
                  title="Mentions you"
                >
                  @
                </span>
              )}
              {unreadCount > 0 && (
                <span
                  className={cn(
                    'min-w-[20px] rounded-full px-1.5 py-0.5 text-center text-xs font-medium',
                    props.highlightUnread
                      ? 'bg-badge-mention text-badge-mention-foreground'
                      : 'bg-badge-unread/90 text-badge-unread-foreground'
                  )}
                  aria-label={`${unreadCount} unread message${unreadCount !== 1 ? 's' : ''}`}
                >
                  {unreadCount}
                </span>
              )}
            </>
          )}
        </span>
        {watch && (
          <span
            className="truncate text-xs tabular-nums text-muted-foreground"
            data-testid="chat-row-watch"
          >
            {watchLineText(watch)}
          </span>
        )}
      </span>
    </div>
  );
}

export interface ChatActionTarget {
  type: 'channel' | 'contact';
  id: string;
  name: string;
  favorite: boolean;
  muted: boolean;
  unreadCount: number;
  /** False for the Public channel, which stays. */
  deletable: boolean;
}

export interface ChatActionHandlers {
  onMarkRead: (type: 'channel' | 'contact', id: string) => void | Promise<void>;
  onToggleFavorite: (type: 'channel' | 'contact', id: string) => void | Promise<void>;
  onToggleMute: (key: string) => void | Promise<void>;
  onDeleteChannel: (key: string) => void | Promise<void>;
  onDeleteContact: (publicKey: string) => void | Promise<void>;
}

/** The row actions, in a sheet from the bottom (a small card on larger screens). */
export function ChatActionsSheet({
  target,
  actions,
  onClose,
}: {
  target: ChatActionTarget | null;
  actions: ChatActionHandlers;
  onClose: () => void;
}) {
  // Keep the last target while the sheet slides out.
  const [shown, setShown] = useState<ChatActionTarget | null>(target);
  if (target && target !== shown) setShown(target);
  const t = target ?? shown;
  const run = (fn: () => void | Promise<void>) => {
    onClose();
    void fn();
  };
  return (
    <Sheet open={target !== null} onOpenChange={(open) => !open && onClose()}>
      <SheetContent
        side="bottom"
        className="rounded-t-othex border-0 bg-surface-1 p-0 md:bottom-6 md:left-1/2 md:right-auto md:w-[420px] md:-translate-x-1/2 md:rounded-othex"
        data-testid="chat-action-sheet"
      >
        <SheetHeader className="px-4 pb-1 pt-4 text-left">
          <SheetTitle className="truncate text-base font-medium">{t?.name ?? ''}</SheetTitle>
          <SheetDescription className="text-sm">
            {t?.type === 'channel' ? 'Channel' : 'Conversation'}
          </SheetDescription>
        </SheetHeader>
        {t && (
          <div className="flex flex-col gap-0.5 px-2 pb-4 pt-1">
            {t.unreadCount > 0 && (
              <SheetRow
                icon={<CheckCheck className="h-5 w-5" />}
                label="Mark as read"
                hint={`${t.unreadCount} unread`}
                onClick={() => run(() => actions.onMarkRead(t.type, t.id))}
              />
            )}
            {t.type === 'channel' && (
              <SheetRow
                icon={t.muted ? <Bell className="h-5 w-5" /> : <BellOff className="h-5 w-5" />}
                label={t.muted ? 'Unmute' : 'Mute'}
                hint={t.muted ? null : 'No unread counts or alerts from this channel'}
                onClick={() => run(() => actions.onToggleMute(t.id))}
              />
            )}
            <SheetRow
              icon={
                <Star
                  className={cn('h-5 w-5', t.favorite && 'fill-current text-favorite')}
                  aria-hidden="true"
                />
              }
              label="Favorite chat"
              pressed={t.favorite}
              hint={t.favorite ? 'On. Tap to remove it from Favorites.' : null}
              onClick={() => run(() => actions.onToggleFavorite(t.type, t.id))}
            />
            {t.deletable && (
              <SheetRow
                icon={<Trash2 className="h-5 w-5" />}
                label={t.type === 'channel' ? 'Delete channel' : 'Delete contact'}
                hint="Asks first. Message history is kept."
                onClick={() =>
                  run(() =>
                    t.type === 'channel'
                      ? actions.onDeleteChannel(t.id)
                      : actions.onDeleteContact(t.id)
                  )
                }
              />
            )}
          </div>
        )}
      </SheetContent>
    </Sheet>
  );
}
