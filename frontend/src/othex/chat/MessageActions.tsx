// Othex: what can be done with one message. Reply stays in the bubble; on small
// screens Copy, Message, About, Delivery and Delete sit in a sheet a tap on "More"
// opens, so rows stay text first. On larger screens they show inline on hover.

import { useId, useState, type MouseEvent, type ReactNode } from 'react';
import { Copy, Info, MessageCircle, MoreHorizontal, Route, Trash2 } from 'lucide-react';

import { cn } from '@/lib/utils';
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetHeader,
  SheetTitle,
} from '../../components/ui/sheet';
import { toast } from '../../components/ui/sonner';
import type { Contact } from '../../types';
import { CopyMessageButton } from '../CopyMessageButton';
import { DeleteMessageButton, deleteWithUndo } from '../DeleteMessageButton';
import { ReplyChip } from '../ReplyChip';
import { DM_UNKNOWN_HINT, SenderButtons, type SenderActions } from '../SenderButtons';
import { useCopyWithFallback } from './CopyFallback';
import { replyExcerpt } from './drafts';
import { SenderChooser } from './SenderChooser';
import { useSmallScreen } from './smallScreen';

export interface MessageActionsProps {
  messageId: number;
  /** The message text (without the channel "Sender: " prefix). */
  text: string;
  /** One of ours: may be deleted from the archive. */
  own: boolean;
  sender: SenderActions;
  onOpenDm?: (contact: Contact) => void;
  onOpenInfo?: (key: string, fromChannel: boolean) => void;
  /** Start a reply (null: no Reply chip). */
  reply: ((name: string) => void) | null;
  replyName: string;
  /** Open the delivery breakdown (null when there is nothing to show). */
  onDetails?: (() => void) | null;
  /** The delivery words, e.g. "2 echoes", shown on the sheet's row. */
  detailsLabel?: string | null;
}

export function SheetRow({
  icon,
  label,
  hint,
  onClick,
  disabled,
  testId,
  title,
  ariaLabel,
  tone,
  pressed,
}: {
  icon: ReactNode;
  label: string;
  hint?: string | null;
  onClick: () => void;
  disabled?: boolean;
  testId?: string;
  title?: string;
  /** Spoken name when it should differ from the label; it must contain the label. */
  ariaLabel?: string;
  tone?: 'destructive';
  /** Toggle rows (Favorite chat) announce their on/off state. */
  pressed?: boolean;
}) {
  const hintId = useId();
  return (
    <button
      type="button"
      onClick={onClick}
      aria-disabled={disabled ? true : undefined}
      aria-label={ariaLabel ?? (hint ? label : undefined)}
      aria-describedby={hint ? hintId : undefined}
      aria-pressed={pressed}
      title={title}
      data-testid={testId}
      className={cn(
        'flex min-h-[56px] w-full items-center gap-3 rounded-othex px-3 py-2 text-left',
        'text-base text-foreground hover:bg-surface-2 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring',
        disabled && 'opacity-50'
      )}
    >
      <span
        className={cn(
          'flex h-6 w-6 flex-shrink-0 items-center justify-center',
          tone === 'destructive' ? 'text-destructive' : 'text-muted-foreground'
        )}
      >
        {icon}
      </span>
      <span className="flex min-w-0 flex-col">
        <span>{label}</span>
        {hint && (
          <span id={hintId} className="text-sm text-muted-foreground">
            {hint}
          </span>
        )}
      </span>
    </button>
  );
}

export function MessageActions(props: MessageActionsProps) {
  const small = useSmallScreen();
  const { reply, replyName } = props;
  if (!small) {
    // Larger screens: Reply always; the other buttons inline, shown on hover or focus
    // (always shown where there is no hover, such as touch screens). Hidden ones keep
    // their width, so nothing moves on hover; the cluster wraps as one piece.
    return (
      <span className="othex-msg-actions ml-1 inline-flex items-center whitespace-nowrap align-middle">
        <span className="inline-flex items-center transition-opacity [@media(hover:hover)]:opacity-0 [@media(hover:hover)]:group-hover/msg:opacity-100 [@media(hover:hover)]:focus-within:opacity-100">
          <CopyMessageButton text={props.text} className="ml-1" />
          {props.own && <DeleteMessageButton messageId={props.messageId} className="-my-2 mr-0" />}
          <SenderButtons
            actions={props.sender}
            onOpenDm={props.onOpenDm}
            onOpenInfo={props.onOpenInfo}
          />
        </span>
        {reply && <ReplyChip name={replyName} onReply={reply} />}
      </span>
    );
  }
  return (
    <span className="othex-msg-actions ml-1 inline-flex items-center whitespace-nowrap align-middle">
      {reply && <ReplyChip name={replyName} onReply={reply} />}
      <MoreSheet {...props} />
    </span>
  );
}

function MoreSheet({
  messageId,
  text,
  own,
  sender,
  onOpenDm,
  onOpenInfo,
  onDetails,
  detailsLabel,
}: MessageActionsProps) {
  const [open, setOpen] = useState(false);
  const [choosing, setChoosing] = useState(false);
  const { copy, fallback } = useCopyWithFallback();
  const dm = onOpenDm ? sender.dm : null;
  const info = onOpenInfo ? sender.info : null;
  const close = () => setOpen(false);
  const onMore = (e: MouseEvent) => {
    e.stopPropagation();
    setOpen(true);
  };
  return (
    <>
      <button
        type="button"
        onClick={onMore}
        aria-label="More actions"
        aria-haspopup="dialog"
        data-othex-more=""
        className="inline-flex h-11 w-11 -my-2 flex-shrink-0 items-center justify-center rounded-md text-muted-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring active:text-primary"
      >
        <MoreHorizontal className="h-4 w-4" aria-hidden="true" />
      </button>
      <Sheet open={open} onOpenChange={setOpen}>
        <SheetContent
          side="bottom"
          className="rounded-t-othex border-0 bg-surface-1 p-0"
          onClick={(e) => e.stopPropagation()}
          data-testid="message-action-sheet"
        >
          <SheetHeader className="px-4 pb-1 pt-4 text-left">
            <SheetTitle className="text-base font-medium">Message</SheetTitle>
            <SheetDescription className="line-clamp-2 text-sm">
              {replyExcerpt(text, 90) || 'No text'}
            </SheetDescription>
          </SheetHeader>
          <div className="flex flex-col gap-0.5 px-2 pb-4 pt-1">
            <SheetRow
              icon={<Copy className="h-5 w-5" />}
              label="Copy text"
              onClick={() => {
                close();
                void copy(text).then((ok) => ok && toast.success('Copied'));
              }}
            />
            {dm && (
              <SheetRow
                icon={<MessageCircle className="h-5 w-5" />}
                label={`Message ${dm.name}`}
                hint={dm.contact ? null : DM_UNKNOWN_HINT}
                disabled={!dm.contact}
                onClick={() => {
                  if (!dm.contact) return;
                  close();
                  if (dm.choices && dm.choices.length > 1) setChoosing(true);
                  else onOpenDm?.(dm.contact);
                }}
              />
            )}
            {info && (
              <SheetRow
                icon={<Info className="h-5 w-5" />}
                label={`About ${info.name}`}
                onClick={() => {
                  close();
                  onOpenInfo?.(info.key, info.fromChannel);
                }}
              />
            )}
            {onDetails && (
              <SheetRow
                icon={<Route className="h-5 w-5" />}
                label="Delivery details"
                hint={detailsLabel}
                onClick={() => {
                  close();
                  onDetails();
                }}
              />
            )}
            {own && (
              <SheetRow
                icon={<Trash2 className="h-5 w-5" />}
                label="Delete from your archive"
                hint="Only here; it already went out on the mesh. Undo for 10 s."
                onClick={() => {
                  close();
                  void deleteWithUndo(messageId);
                }}
              />
            )}
          </div>
        </SheetContent>
      </Sheet>
      {dm?.choices && dm.choices.length > 1 && (
        <SenderChooser
          name={dm.name}
          choices={dm.choices}
          open={choosing}
          onOpenChange={setChoosing}
          onPick={(c) => onOpenDm?.(c)}
        />
      )}
      {fallback}
    </>
  );
}
