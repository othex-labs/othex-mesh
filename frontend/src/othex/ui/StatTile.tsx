import type { ReactNode } from 'react';

import { cn } from '@/lib/utils';
import { ToneDot, type Tone } from './tone';

export interface StatTileProps {
  label: string;
  value: ReactNode;
  /** Small gray line under the value (unit, time, comparison). Wraps to two lines. */
  hint?: ReactNode;
  /** Adds a small tone dot before the label. */
  tone?: Tone;
  /** Usually a <Sparkline />. It shrinks first and drops below the value in narrow tiles. */
  sparkline?: ReactNode;
  /** Makes the whole tile a button (for example, opens the page behind the number). */
  onClick?: () => void;
  className?: string;
}

/**
 * Tile grids sized by the space they get, not the window: two columns on narrow
 * panes, more only while each tile keeps about 156px. `TILE_GRID_3` stops at
 * three columns (six tiles read as 3 x 2), `TILE_GRID_4` at four.
 */
export const TILE_GRID_3 =
  'grid gap-2 grid-cols-[repeat(auto-fit,minmax(max(min(156px,calc(50%_-_4px)),calc(33.34%_-_6px)),1fr))]';
export const TILE_GRID_4 =
  'grid gap-2 grid-cols-[repeat(auto-fit,minmax(max(min(156px,calc(50%_-_4px)),calc(25%_-_6px)),1fr))]';

/** Othex UI: one number with its label, an optional tone dot and sparkline. */
export function StatTile({
  label,
  value,
  hint,
  tone,
  sparkline,
  onClick,
  className,
}: StatTileProps) {
  const Tag = onClick ? 'button' : 'div';
  return (
    <Tag
      {...(onClick ? { type: 'button' as const, onClick } : {})}
      className={cn(
        'flex h-full min-w-0 flex-col gap-1 rounded-[10px] bg-card p-3',
        onClick &&
          'min-h-11 w-full text-left hover:bg-surface-2 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring',
        className
      )}
    >
      <span className="flex min-w-0 items-center gap-2 text-sm text-muted-foreground">
        {tone ? <ToneDot tone={tone} /> : null}
        <span className="truncate">{label}</span>
      </span>
      <span className="flex min-w-0 flex-wrap items-end justify-between gap-x-2 gap-y-1">
        <span
          data-testid="othex-stat-value"
          className="whitespace-nowrap text-xl font-medium leading-tight text-foreground tabular-nums"
        >
          {value}
        </span>
        {sparkline ? (
          <span
            data-testid="othex-stat-spark"
            className="flex min-w-10 max-w-20 flex-1 basis-10 justify-end [&>svg]:h-5 [&>svg]:w-full"
          >
            {sparkline}
          </span>
        ) : null}
      </span>
      {hint ? (
        <span
          data-testid="othex-stat-hint"
          title={typeof hint === 'string' ? hint : undefined}
          className="line-clamp-2 text-xs leading-4 text-muted-foreground"
        >
          {hint}
        </span>
      ) : null}
    </Tag>
  );
}
