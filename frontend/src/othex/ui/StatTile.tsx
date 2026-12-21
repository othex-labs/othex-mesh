import type { ReactNode } from 'react';

import { cn } from '@/lib/utils';
import { ToneDot, type Tone } from './tone';

export interface StatTileProps {
  label: string;
  value: ReactNode;
  /** Small gray line under the value (unit, time, comparison). */
  hint?: ReactNode;
  /** Adds a small tone dot before the label. */
  tone?: Tone;
  /** Usually a <Sparkline />. */
  sparkline?: ReactNode;
  className?: string;
}

/** Othex UI: one number with its label, an optional tone dot and sparkline. */
export function StatTile({ label, value, hint, tone, sparkline, className }: StatTileProps) {
  return (
    <div className={cn('flex min-w-0 flex-col gap-1 rounded-[10px] bg-card p-3', className)}>
      <div className="flex min-w-0 items-center gap-2 text-sm text-muted-foreground">
        {tone ? <ToneDot tone={tone} /> : null}
        <span className="truncate">{label}</span>
      </div>
      <div className="flex min-w-0 items-end justify-between gap-2">
        <span className="truncate text-xl font-medium leading-tight text-foreground tabular-nums">
          {value}
        </span>
        {sparkline}
      </div>
      {hint ? <div className="truncate text-xs text-muted-foreground">{hint}</div> : null}
    </div>
  );
}
