// Othex: small previews under messages that carry a meshpic.org link.
//
// The browser loads them straight from meshpic.org (never through this
// server), without a referrer. Loading one shows meshpic this device's
// address, so by default each preview waits for a tap ("Show image");
// Settings > Images can load them automatically. The message text itself is
// untouched and stays selectable.

import { memo, useState, type MouseEvent } from 'react';
import { ExternalLink, ImageIcon, RefreshCw } from 'lucide-react';

import { Dialog, DialogContent, DialogDescription, DialogTitle } from '../../components/ui/dialog';
import { cn } from '../../lib/utils';
import { SAFE_LINK_PROPS } from '../linkSafety';
import { findMeshpicIds, meshpicImageUrl, meshpicPageUrl, meshpicThumbUrl } from './links';
import { useMeshpicPrefs } from './prefs';

const stop = (e: MouseEvent) => e.stopPropagation();

const PILL =
  'inline-flex min-h-[44px] items-center gap-2 rounded-othex px-3 text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring';

/** "Image 1", "Image 2" when a message has several; plain "Image" for one. */
export function previewLabel(index: number, total: number): string {
  return total > 1 ? `Image ${index + 1}` : 'Image';
}

function PreviewItem({ id, label, autoLoad }: { id: string; label: string; autoLoad: boolean }) {
  const [shown, setShown] = useState(false);
  const [failed, setFailed] = useState(false);
  // Retry mounts a fresh <img>, so the browser asks meshpic.org again.
  const [attempt, setAttempt] = useState(0);
  const [open, setOpen] = useState(false);
  const page = meshpicPageUrl(id);
  const lower = label.toLowerCase();

  if (!autoLoad && !shown) {
    return (
      <button
        type="button"
        onClick={(e) => {
          e.stopPropagation();
          setShown(true);
        }}
        className={cn(
          PILL,
          'bg-surface-2 text-muted-foreground hover:bg-surface-3 hover:text-foreground'
        )}
        aria-label={`Show ${lower} from meshpic.org/${id}`}
        title="Loads the image from meshpic.org"
      >
        <ImageIcon className="h-4 w-4" aria-hidden="true" />
        Show {lower}
      </button>
    );
  }

  if (failed) {
    return (
      <span
        className="inline-flex flex-wrap items-center gap-x-2 gap-y-1 text-sm text-muted-foreground"
        data-testid="meshpic-failed"
      >
        <span className="inline-flex min-h-[44px] items-center gap-2">
          <ImageIcon className="h-4 w-4" aria-hidden="true" />
          {label} not available. It may have expired.
        </span>
        <button
          type="button"
          onClick={(e) => {
            e.stopPropagation();
            setFailed(false);
            setAttempt((n) => n + 1);
          }}
          className={cn(
            PILL,
            'bg-[hsl(var(--othex-button))] text-[hsl(var(--othex-button-foreground))] hover:bg-[hsl(var(--othex-button-hover))]'
          )}
          aria-label={`Retry ${lower}`}
        >
          <RefreshCw className="h-4 w-4" aria-hidden="true" />
          Retry
        </button>
        <a
          href={page}
          {...SAFE_LINK_PROPS}
          className={cn(PILL, 'text-muted-foreground underline-offset-4 hover:underline')}
          onClick={stop}
        >
          Open
        </a>
      </span>
    );
  }

  return (
    <>
      <span className="inline-flex flex-col items-start gap-1">
        <button
          type="button"
          onClick={(e) => {
            e.stopPropagation();
            setOpen(true);
          }}
          className="block rounded-othex focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
          aria-label={`Open ${lower} full size (meshpic.org/${id})`}
        >
          <img
            key={attempt}
            src={meshpicThumbUrl(id)}
            alt={`${label} from meshpic.org/${id}`}
            referrerPolicy="no-referrer"
            loading="lazy"
            decoding="async"
            draggable={false}
            onError={() => setFailed(true)}
            className="block max-h-40 min-h-[44px] min-w-[44px] max-w-[min(240px,100%)] rounded-othex bg-surface-2 object-contain"
          />
        </button>
        {label !== 'Image' && (
          <span className="text-[0.8125rem] text-muted-foreground">{label}</span>
        )}
      </span>
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent className="max-h-[96dvh] max-w-[96vw] gap-2 p-3 sm:max-w-3xl">
          <DialogTitle className="text-sm font-normal">
            {label} · meshpic.org/{id}
          </DialogTitle>
          <DialogDescription className="sr-only">The image at full size</DialogDescription>
          <img
            src={meshpicImageUrl(id)}
            alt={`${label} from meshpic.org/${id}, full size`}
            referrerPolicy="no-referrer"
            decoding="async"
            className="mx-auto max-h-[80dvh] max-w-full rounded object-contain"
          />
          <a
            href={page}
            {...SAFE_LINK_PROPS}
            className="inline-flex min-h-[44px] items-center gap-2 self-start text-sm text-muted-foreground underline-offset-4 hover:underline"
          >
            <ExternalLink className="h-4 w-4" aria-hidden="true" />
            Open on meshpic.org
          </a>
        </DialogContent>
      </Dialog>
    </>
  );
}

export const MeshpicPreviews = memo(function MeshpicPreviews({ text }: { text: string }) {
  const prefs = useMeshpicPrefs();
  const ids = findMeshpicIds(text);
  if (ids.length === 0) return null;
  return (
    <div
      className="othex-meshpic mt-1 flex flex-wrap items-start gap-2"
      data-testid="meshpic-previews"
    >
      {ids.map((id, i) => (
        <PreviewItem
          key={id}
          id={id}
          label={previewLabel(i, ids.length)}
          autoLoad={prefs.autoLoad}
        />
      ))}
    </div>
  );
});
