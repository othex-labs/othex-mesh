// Othex: images this app uploaded to meshpic.org, with their time left and Delete.

import { useCallback, useEffect, useRef, useState } from 'react';
import { ImageIcon, RefreshCw, Trash2 } from 'lucide-react';

import { Button } from '../../components/ui/button';
import { toast } from '../../components/ui/sonner';
import { cn } from '../../lib/utils';
import { deleteUpload, expiresIn, listUploads, MeshpicApiError, type MyUpload } from './api';
import { isMeshpicId, meshpicThumbUrl } from './links';
import { useMeshpicPrefs } from './prefs';

const NOTE = 'text-xs leading-snug text-muted-foreground';

/** "Expires in 55 min · 0 views". */
export function uploadStatusLine(
  u: Pick<MyUpload, 'expires_at' | 'view_count'>,
  now = Date.now()
): string {
  const left = expiresIn(u.expires_at, now);
  const expiry =
    left === 'expired' ? 'Expired' : left === 'unknown' ? 'Expiry unknown' : `Expires ${left}`;
  if (u.view_count === null || u.view_count === undefined) return expiry;
  return `${expiry} · ${u.view_count} view${u.view_count === 1 ? '' : 's'}`;
}

/**
 * The small image, loaded from meshpic.org without a referrer. With "Tap to
 * load" in Settings > Images it waits for a tap, like previews in chats.
 */
function UploadThumb({ id }: { id: string }) {
  const { autoLoad } = useMeshpicPrefs();
  const [shown, setShown] = useState(false);
  const [failed, setFailed] = useState(false);
  const box =
    'flex h-12 w-12 flex-shrink-0 items-center justify-center overflow-hidden rounded-othex bg-surface-2 text-muted-foreground';
  if (!isMeshpicId(id) || failed) {
    return (
      <span className={box} aria-hidden="true">
        <ImageIcon className="h-5 w-5" />
      </span>
    );
  }
  if (!autoLoad && !shown) {
    return (
      <button
        type="button"
        className={cn(
          box,
          'hover:bg-surface-3 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring'
        )}
        onClick={() => setShown(true)}
        aria-label={`Show the image for meshpic.org/${id}`}
        title="Loads the image from meshpic.org"
      >
        <ImageIcon className="h-5 w-5" aria-hidden="true" />
      </button>
    );
  }
  return (
    <span className={box}>
      <img
        src={meshpicThumbUrl(id)}
        alt=""
        referrerPolicy="no-referrer"
        loading="lazy"
        decoding="async"
        draggable={false}
        onError={() => setFailed(true)}
        className="h-full w-full object-cover"
        data-testid="upload-thumb"
      />
    </span>
  );
}

export function MyUploads({
  className,
  refreshKey = 0,
}: {
  className?: string;
  refreshKey?: number;
}) {
  const [items, setItems] = useState<MyUpload[] | null>(null);
  const [truncated, setTruncated] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [armed, setArmed] = useState<string | null>(null);
  const [deleting, setDeleting] = useState<string | null>(null);
  const armTimer = useRef<number | undefined>(undefined);

  const load = useCallback(async (signal?: AbortSignal) => {
    setLoading(true);
    try {
      const list = await listUploads(signal);
      setItems(list.uploads);
      setTruncated(list.truncated);
      setError(null);
    } catch (err) {
      if (err instanceof DOMException && err.name === 'AbortError') return;
      setError(err instanceof Error ? err.message : 'The list could not be loaded.');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    const ctl = new AbortController();
    void load(ctl.signal);
    return () => ctl.abort();
  }, [load, refreshKey]);

  useEffect(() => () => window.clearTimeout(armTimer.current), []);

  const onDelete = async (id: string) => {
    if (armed !== id) {
      // First tap asks; a second tap within a few seconds deletes.
      setArmed(id);
      window.clearTimeout(armTimer.current);
      armTimer.current = window.setTimeout(() => setArmed(null), 4000);
      return;
    }
    setArmed(null);
    setDeleting(id);
    try {
      const result = await deleteUpload(id);
      setItems((prev) => (prev ?? []).filter((u) => u.short_id !== id));
      if (result.deleted) {
        toast.success('Deleted from meshpic.org. The link no longer works.');
      } else {
        toast.info('meshpic.org did not find it', {
          description:
            'It may have expired already, or it belongs to an older meshpic session. Open the link to check.',
        });
      }
    } catch (err) {
      toast.error('Not deleted', {
        description: err instanceof MeshpicApiError ? err.message : 'Try again later.',
      });
    } finally {
      setDeleting(null);
    }
  };

  return (
    <div className={cn('space-y-2', className)}>
      <div className="flex items-center justify-between gap-2">
        <h4 className="text-sm font-normal text-foreground">My uploads</h4>
        <button
          type="button"
          onClick={() => void load()}
          disabled={loading}
          aria-label="Refresh my uploads"
          title="Refresh"
          className="inline-flex h-11 w-11 items-center justify-center rounded-md text-muted-foreground hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50"
        >
          <RefreshCw className={cn('h-4 w-4', loading && 'animate-spin')} aria-hidden="true" />
        </button>
      </div>
      {error && (
        <p className="text-xs leading-snug text-warning" role="status">
          {error}
        </p>
      )}
      {items !== null && items.length === 0 && !error && (
        <p className={NOTE}>
          None right now. Images uploaded from this app show here until they expire.
        </p>
      )}
      {items && items.length > 0 && (
        <ul className="space-y-1" aria-label="My uploads">
          {items.map((u) => (
            <li
              key={u.short_id}
              className="flex min-h-[56px] items-center gap-3 rounded-othex px-2 py-1 hover:bg-surface-2"
            >
              <UploadThumb id={u.short_id} />
              <span className="min-w-0 flex-1">
                <span className="block truncate text-sm text-foreground select-text">
                  {u.link.replace(/^https?:\/\//i, '')}
                </span>
                <span className="block text-[0.8125rem] leading-snug text-muted-foreground">
                  {uploadStatusLine(u)}
                </span>
              </span>
              <Button
                type="button"
                variant={armed === u.short_id ? 'destructive' : 'secondary'}
                className="min-h-[44px] shrink-0 gap-1 font-normal"
                disabled={deleting === u.short_id}
                onClick={() => void onDelete(u.short_id)}
                aria-label={
                  armed === u.short_id ? `Tap again to delete ${u.link}` : `Delete ${u.link}`
                }
              >
                <Trash2 className="h-4 w-4" aria-hidden="true" />
                {deleting === u.short_id
                  ? 'Deleting...'
                  : armed === u.short_id
                    ? 'Sure?'
                    : 'Delete'}
              </Button>
            </li>
          ))}
        </ul>
      )}
      {truncated && (
        <p className={NOTE}>Showing the newest uploads only. The rest still expire on time.</p>
      )}
    </div>
  );
}
