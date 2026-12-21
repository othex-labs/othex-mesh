// Othex: the messages deleted from the archive in the last 24 hours, newest
// first, each with where it was, a short excerpt, how long Restore still works,
// and a Restore button. Only our own sends can be deleted, so only those show.

import { useCallback, useEffect, useState } from 'react';
import { Trash2 } from 'lucide-react';

import { cn } from '@/lib/utils';
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetHeader,
  SheetTitle,
} from '../../components/ui/sheet';
import { toast } from '../../components/ui/sonner';
import type { Channel, Contact } from '../../types';
import { parseSenderFromText } from '../../utils/messageParser';
import { DELETED_URL, restoreMessage } from '../deletedMessages';
import { EmptyState } from '../ui';

export interface RecentlyDeletedItem {
  message_id: number;
  deleted_at: number;
  purge_at: number;
  type: string;
  conversation_key: string;
  text: string;
  received_at: number | null;
}

export const RECENT_DELETED_URL = `${DELETED_URL}/deleted/recent`;

export async function fetchRecentlyDeleted(): Promise<{
  items: RecentlyDeletedItem[];
  now: number;
}> {
  const res = await fetch(RECENT_DELETED_URL, { credentials: 'same-origin' });
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  const body = (await res.json()) as { items?: RecentlyDeletedItem[]; now?: number };
  return {
    items: Array.isArray(body.items) ? body.items : [],
    now: typeof body.now === 'number' ? body.now : Date.now() / 1000,
  };
}

/** "Restore within 23 h", "… 40 min", or "Restore ends soon" in the last minute. */
export function restoreTimeLeft(purgeAt: number, now: number): string {
  const left = purgeAt - now;
  if (left < 60) return 'Restore ends soon';
  if (left < 3600) return `Restore within ${Math.floor(left / 60)} min`;
  return `Restore within ${Math.floor(left / 3600)} h`;
}

function placeName(
  item: Pick<RecentlyDeletedItem, 'type' | 'conversation_key'>,
  channels: readonly Channel[],
  contacts: readonly Contact[]
): string {
  const key = item.conversation_key.toLowerCase();
  if (item.type === 'CHAN') {
    return channels.find((c) => c.key.toLowerCase() === key)?.name ?? 'A channel';
  }
  const c = contacts.find((x) => x.public_key.toLowerCase() === key);
  return c?.name ? `Direct to ${c.name}` : 'A direct message';
}

export function RecentlyDeletedSheet({
  open,
  onOpenChange,
  channels,
  contacts,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  channels: readonly Channel[];
  contacts: readonly Contact[];
}) {
  const [items, setItems] = useState<RecentlyDeletedItem[] | null>(null);
  const [now, setNow] = useState(0);
  const [error, setError] = useState(false);
  const [busy, setBusy] = useState<number | null>(null);

  const load = useCallback(async () => {
    setError(false);
    try {
      const got = await fetchRecentlyDeleted();
      setItems(got.items);
      setNow(got.now);
    } catch {
      setError(true);
    }
  }, []);

  useEffect(() => {
    if (open) void load();
  }, [open, load]);

  const restore = async (id: number) => {
    setBusy(id);
    try {
      await restoreMessage(id);
      setItems((prev) => prev?.filter((i) => i.message_id !== id) ?? null);
      toast.success('Message restored');
    } catch (err) {
      toast.error('Could not restore', {
        description: err instanceof Error ? err.message : undefined,
      });
    } finally {
      setBusy(null);
    }
  };

  return (
    <Sheet open={open} onOpenChange={onOpenChange}>
      <SheetContent
        side="bottom"
        className="max-h-[80vh] overflow-y-auto rounded-t-othex border-0 bg-surface-1 p-0 md:bottom-6 md:left-1/2 md:right-auto md:w-[480px] md:-translate-x-1/2 md:rounded-othex"
        data-testid="recently-deleted-sheet"
      >
        <SheetHeader className="px-4 pb-2 pt-4 text-left">
          <SheetTitle className="text-base font-medium">Recently deleted</SheetTitle>
          <SheetDescription className="text-sm">
            Messages you deleted from your archive. Each one can be restored for 24 hours.
          </SheetDescription>
        </SheetHeader>
        <div className="flex flex-col gap-1 px-2 pb-4">
          {error && (
            <div className="flex items-center gap-3 px-2 py-2 text-sm text-muted-foreground">
              <span className="flex-1">Could not load the list.</span>
              <button
                type="button"
                onClick={() => void load()}
                className="h-11 rounded-othex bg-[hsl(var(--othex-button))] px-4 text-sm text-[hsl(var(--othex-button-foreground))] hover:bg-[hsl(var(--othex-button-hover))]"
              >
                Retry
              </button>
            </div>
          )}
          {!error && items === null && (
            <p className="px-2 py-3 text-sm text-muted-foreground">Loading…</p>
          )}
          {!error && items?.length === 0 && (
            <EmptyState
              icon={<Trash2 className="h-6 w-6" />}
              text="Nothing deleted lately. Messages you delete stay here for 24 hours."
            />
          )}
          {items?.map((item) => {
            const body = item.type === 'CHAN' ? parseSenderFromText(item.text).content : item.text;
            return (
              <div
                key={item.message_id}
                className="flex min-h-[56px] items-center gap-3 rounded-othex px-2 py-2"
                data-testid="recently-deleted-item"
              >
                <span className="flex min-w-0 flex-1 flex-col">
                  <span className="truncate text-[0.9375rem] text-foreground/90">
                    {placeName(item, channels, contacts)}
                  </span>
                  <span className="line-clamp-2 text-sm text-muted-foreground">
                    {body.replace(/\s+/g, ' ').trim() || 'No text'}
                  </span>
                  <span className="text-[0.8125rem] text-faint">
                    {restoreTimeLeft(item.purge_at, now)}
                  </span>
                </span>
                <button
                  type="button"
                  disabled={busy !== null}
                  onClick={() => void restore(item.message_id)}
                  className={cn(
                    'h-11 flex-shrink-0 rounded-othex bg-[hsl(var(--othex-button))] px-4 text-sm text-[hsl(var(--othex-button-foreground))] hover:bg-[hsl(var(--othex-button-hover))]',
                    busy !== null && 'opacity-60'
                  )}
                >
                  {busy === item.message_id ? 'Restoring…' : 'Restore'}
                </button>
              </div>
            );
          })}
        </div>
      </SheetContent>
    </Sheet>
  );
}
