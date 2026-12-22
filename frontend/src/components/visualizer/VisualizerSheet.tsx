import { useEffect, useRef, type ReactNode } from 'react';
import { X } from 'lucide-react';
import type { Contact } from '../../types';
import { isValidLocation } from '../../utils/pathUtils';
import { openMapFocus, openNodePage } from '../../othex/nav';
import { isFullPublicKey } from '../../othex/networkApi';

/**
 * Othex 1.2.0: graph node ids are 12-character key prefixes. Find the one
 * contact behind an id, or null when none or several match (never guess).
 */
export function resolveVisualizerNode(
  nodeId: string | null,
  contacts: readonly Contact[],
  ambiguous = false
): Contact | null {
  if (!nodeId || ambiguous || !/^[0-9a-f]{12,}$/i.test(nodeId)) return null;
  const prefix = nodeId.toLowerCase();
  let found: Contact | null = null;
  for (const c of contacts) {
    if (!isFullPublicKey(c.public_key) || !c.public_key.toLowerCase().startsWith(prefix)) continue;
    if (found && found.public_key.toLowerCase() !== c.public_key.toLowerCase()) return null;
    found = c;
  }
  return found;
}

/** Othex 1.2.0: onward links for a node the graph can name for certain. */
export function VisualizerNodeActions({ contact }: { contact: Contact | null }) {
  if (!contact) return null;
  const key = contact.public_key;
  const action =
    'inline-flex min-h-[44px] items-center rounded-othex px-3 text-sm text-primary hover:bg-surface-3 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring';
  return (
    <div className="-ml-3 flex flex-wrap gap-1 pb-2" data-testid="viz-node-actions">
      <button type="button" className={action} onClick={() => openNodePage(key)}>
        View node
      </button>
      {isValidLocation(contact.lat, contact.lon) ? (
        <button type="button" className={action} onClick={() => openMapFocus(key)}>
          Show on map
        </button>
      ) : null}
    </div>
  );
}

interface VisualizerSheetProps {
  /** DOM id, so the button that opens it can point at it (aria-controls). */
  id: string;
  title: ReactNode;
  /** One line under the title. */
  summary?: ReactNode;
  onClose: () => void;
  children: ReactNode;
}

/**
 * A sheet over the graph: bottom sheet on small screens, side panel on wider ones.
 * Never taller than 70% on small screens, so the graph stays in view and live.
 */
export function VisualizerSheet({ id, title, summary, onClose, children }: VisualizerSheetProps) {
  const ref = useRef<HTMLDivElement>(null);
  const titleId = `${id}-title`;

  // Move focus into the sheet when it opens, so keyboard and screen reader users land on it.
  useEffect(() => {
    ref.current?.focus({ preventScroll: true });
  }, []);

  return (
    <div
      ref={ref}
      id={id}
      role="dialog"
      aria-modal="false"
      aria-labelledby={titleId}
      tabIndex={-1}
      onKeyDown={(event) => {
        if (event.key === 'Escape') {
          event.stopPropagation();
          onClose();
        }
      }}
      className="absolute inset-x-0 bottom-0 z-20 flex max-h-[70%] flex-col rounded-t-othex bg-surface-2 text-sm text-muted-foreground focus:outline-none md:inset-x-auto md:bottom-3 md:right-3 md:max-h-[calc(100%-1.5rem)] md:w-[22rem] md:rounded-othex"
    >
      <div className="flex min-h-11 items-center gap-2 pl-4 pr-1 pt-1">
        <div className="min-w-0 flex-1">
          <h2 id={titleId} className="truncate text-sm font-normal text-foreground">
            {title}
          </h2>
          {summary ? <p className="truncate text-xs text-muted-foreground">{summary}</p> : null}
        </div>
        <button
          type="button"
          onClick={onClose}
          aria-label="Close"
          className="inline-flex h-11 w-11 shrink-0 items-center justify-center rounded-othex text-muted-foreground hover:bg-surface-3 hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
        >
          <X className="h-5 w-5" aria-hidden="true" />
        </button>
      </div>
      <div className="min-h-0 flex-1 overflow-y-auto overscroll-contain px-4 pb-[max(1rem,env(safe-area-inset-bottom))] pt-1">
        {children}
      </div>
    </div>
  );
}
