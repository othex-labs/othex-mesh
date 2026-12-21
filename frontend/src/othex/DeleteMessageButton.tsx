import { useState, type MouseEvent } from 'react';
import { Trash2 } from 'lucide-react';

import { toast } from '../components/ui/sonner';
import { cn } from '@/lib/utils';
import { DELETED_TOAST, UNDO_SECONDS, deleteMessage, restoreMessage } from './deletedMessages';

/**
 * Othex: delete one of our own sent messages from the archive.
 *
 * Deletes at once and offers Undo for 10 s; the message already went out on
 * the mesh, so this only removes it here (on every device), never on air.
 * deleteWithUndo is the same action for the message action sheet; it returns
 * false when the delete failed.
 */
export async function deleteWithUndo(messageId: number): Promise<boolean> {
  try {
    await deleteMessage(messageId);
  } catch (err) {
    toast.error('Could not delete the message', {
      description: err instanceof Error ? err.message : undefined,
    });
    return false;
  }
  toast(DELETED_TOAST, {
    id: `othex-deleted-${messageId}`,
    duration: UNDO_SECONDS * 1000,
    action: {
      label: 'Undo',
      onClick: () => {
        restoreMessage(messageId).catch((err: unknown) => {
          toast.error('Could not undo the delete', {
            description: err instanceof Error ? err.message : undefined,
          });
        });
      },
    },
  });
  return true;
}

export function DeleteMessageButton({
  messageId,
  className,
}: {
  messageId: number;
  className?: string;
}) {
  const [busy, setBusy] = useState(false);
  const onClick = async (e: MouseEvent) => {
    e.stopPropagation();
    if (busy) return;
    setBusy(true);
    try {
      await deleteWithUndo(messageId);
    } finally {
      setBusy(false);
    }
  };
  return (
    <button
      type="button"
      onClick={onClick}
      disabled={busy}
      title="Delete from your archive"
      aria-label="Delete from your archive"
      data-othex-delete
      className={cn(
        'othex-delete inline-flex h-11 w-11 -my-3 -mr-3 items-center justify-center align-middle rounded-md',
        'text-muted-foreground opacity-60 hover:opacity-100 hover:text-primary',
        'focus-visible:opacity-100 focus-visible:text-primary',
        'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring',
        'disabled:opacity-30',
        className
      )}
    >
      <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
    </button>
  );
}
