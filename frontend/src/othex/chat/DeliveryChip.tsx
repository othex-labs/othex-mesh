// Othex: delivery in plain words on our own messages ("Delivered", "2 echoes",
// "Not heard yet") with a clear glyph, and a visible Resend chip. Othex 1.1.7:
// "· mesh 33" links to the mesh analyzer's page for the packet.

import type { MouseEvent } from 'react';
import { Check, CheckCheck, Clock, ExternalLink, RotateCcw } from 'lucide-react';

import { cn } from '@/lib/utils';
import type { Message } from '../../types';
import { useMeshHeard } from './meshHeard';
import { offersResend, sentLabel, type DeliveryLabel } from './messageMeta';

const TAP =
  'h-11 -my-2 rounded-md px-1 hover:text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring';

function MeshLink({ mesh }: { mesh: NonNullable<DeliveryLabel['mesh']> }) {
  if (!mesh.url) {
    // 1.2.0: analyzer lookups are off, so no link to it
    return (
      <span className="text-muted-foreground" data-testid="mesh-heard-link">
        mesh {mesh.count}
      </span>
    );
  }
  return (
    <a
      href={mesh.url}
      target="_blank"
      rel="noopener noreferrer"
      onClick={(e: MouseEvent) => e.stopPropagation()}
      title={`Seen ${mesh.count} ${mesh.count === 1 ? 'time' : 'times'} on the mesh analyzer`}
      aria-label={`Seen ${mesh.count} ${mesh.count === 1 ? 'time' : 'times'} on the mesh analyzer (opens in a new tab)`}
      data-testid="mesh-heard-link"
      className={cn('inline-flex items-center gap-0.5 text-muted-foreground no-underline', TAP)}
    >
      mesh {mesh.count}
      {/* 1.2.0: the same new-tab cue as every mesh analyzer link */}
      <ExternalLink className="h-3 w-3 shrink-0" aria-hidden="true" />
    </a>
  );
}

export function DeliveryChip({
  label,
  onOpen,
}: {
  label: DeliveryLabel;
  /** Opens the full breakdown; null when there is nothing more to show. */
  onOpen: (() => void) | null;
}) {
  const many = label.tone === 'ok' && /^[2-9]|^\d{2,}/.test(label.text);
  const Icon = label.tone === 'ok' ? (many ? CheckCheck : Check) : Clock;
  // With a mesh part, the link is its own tap target next to the echo words.
  const words = label.mesh ? (label.base ?? '') : label.text;
  const body = (
    <>
      <Icon
        className={cn('h-3.5 w-3.5', label.tone === 'ok' ? 'text-primary' : 'opacity-70')}
        aria-hidden="true"
      />
      {words}
    </>
  );
  const cls =
    'ml-2 inline-flex items-center gap-1 whitespace-nowrap align-middle text-[0.8125rem] text-muted-foreground';
  if (label.mesh) {
    const lead = onOpen ? (
      <button
        type="button"
        onClick={(e: MouseEvent) => {
          e.stopPropagation();
          onOpen();
        }}
        title={label.detail}
        aria-label={`${label.detail}. Show delivery details`}
        data-testid="delivery-label"
        className={cn('inline-flex items-center gap-1', TAP)}
      >
        {body}
      </button>
    ) : (
      <span
        className="inline-flex items-center gap-1"
        title={label.detail}
        data-testid="delivery-label"
      >
        {body}
      </span>
    );
    return (
      <span className={cls} data-testid="delivery-chip">
        {lead}
        {words ? <span aria-hidden="true">·</span> : null}
        <MeshLink mesh={label.mesh} />
      </span>
    );
  }
  if (!onOpen) {
    return (
      <span className={cls} title={label.detail} data-testid="delivery-label">
        {body}
      </span>
    );
  }
  return (
    <button
      type="button"
      onClick={(e: MouseEvent) => {
        e.stopPropagation();
        onOpen();
      }}
      title={label.detail}
      aria-label={`${label.detail}. Show delivery details`}
      data-testid="delivery-label"
      className={cn(cls, TAP)}
    >
      {body}
    </button>
  );
}

export function ResendChip({ onOpen }: { onOpen: () => void }) {
  return (
    <button
      type="button"
      onClick={(e: MouseEvent) => {
        e.stopPropagation();
        onOpen();
      }}
      aria-label="Resend: no repeater has passed it on yet"
      data-testid="resend-chip"
      className="group ml-1 inline-flex h-11 -my-2 items-center align-middle rounded-md px-1 focus-visible:outline-none"
    >
      <span className="inline-flex h-7 items-center gap-1 rounded-full bg-[hsl(var(--othex-button))] px-2.5 text-[0.8125rem] leading-none text-[hsl(var(--othex-button-foreground))] group-hover:bg-[hsl(var(--othex-button-hover))] group-focus-visible:ring-2 group-focus-visible:ring-ring">
        <RotateCcw className="h-3.5 w-3.5" aria-hidden="true" />
        Resend
      </span>
    </button>
  );
}

/**
 * Othex 1.1.7: the delivery chip of one of our sends, with what the mesh
 * analyzer saw (channel sends), and Resend when nothing heard it.
 */
export function OwnDelivery({
  msg,
  nowSeconds,
  onOpen,
  onResend,
}: {
  msg: Message;
  nowSeconds: number;
  /** Opens the full breakdown; null when there is nothing more to show. */
  onOpen: (() => void) | null;
  /** Opens the breakdown with Resend; null when resending is not possible here. */
  onResend: (() => void) | null;
}) {
  const isChan = msg.type === 'CHAN';
  const record = useMeshHeard(msg.id, isChan);
  const mesh = isChan ? (record === undefined ? 'loading' : record) : undefined;
  return (
    <>
      <DeliveryChip label={sentLabel(msg, mesh)} onOpen={onOpen} />
      {onResend && offersResend(msg, nowSeconds, mesh) && <ResendChip onOpen={onResend} />}
    </>
  );
}
