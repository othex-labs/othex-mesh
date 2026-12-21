// Othex: delivery in plain words on our own messages ("Delivered", "2 echoes",
// "Not heard yet") with a clear glyph, and a visible Resend chip.

import type { MouseEvent } from 'react';
import { Check, CheckCheck, Clock, RotateCcw } from 'lucide-react';

import { cn } from '@/lib/utils';
import type { DeliveryLabel } from './messageMeta';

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
  const body = (
    <>
      <Icon
        className={cn('h-3.5 w-3.5', label.tone === 'ok' ? 'text-primary' : 'opacity-70')}
        aria-hidden="true"
      />
      {label.text}
    </>
  );
  const cls =
    'ml-2 inline-flex items-center gap-1 whitespace-nowrap align-middle text-[0.8125rem] text-muted-foreground';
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
      className={cn(
        cls,
        'h-11 -my-3 rounded-md px-1 hover:text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring'
      )}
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
      className="group ml-1 inline-flex h-11 -my-3 items-center align-middle rounded-md px-1 focus-visible:outline-none"
    >
      <span className="inline-flex h-7 items-center gap-1 rounded-full bg-[hsl(var(--othex-button))] px-2.5 text-[0.8125rem] leading-none text-[hsl(var(--othex-button-foreground))] group-hover:bg-[hsl(var(--othex-button-hover))] group-focus-visible:ring-2 group-focus-visible:ring-ring">
        <RotateCcw className="h-3.5 w-3.5" aria-hidden="true" />
        Resend
      </span>
    </button>
  );
}
