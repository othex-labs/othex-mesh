import type { ReactNode } from 'react';

import { cn } from '@/lib/utils';
import { ToneDot, type Tone } from './tone';

export interface StatusPillProps {
  tone: Tone;
  children: ReactNode;
  className?: string;
}

/** Othex UI: a calm status label with a tone dot. */
export function StatusPill({ tone, children, className }: StatusPillProps) {
  return (
    <span
      data-tone={tone}
      className={cn(
        'inline-flex max-w-full items-center gap-1.5 whitespace-nowrap rounded-full bg-muted px-2.5 py-0.5 text-sm text-muted-foreground',
        className
      )}
    >
      <ToneDot tone={tone} />
      <span className="truncate">{children}</span>
    </span>
  );
}
