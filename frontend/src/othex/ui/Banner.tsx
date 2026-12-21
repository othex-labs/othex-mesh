import type { ReactNode } from 'react';

import { cn } from '@/lib/utils';
import { ToneDot, type Tone } from './tone';

export interface BannerAction {
  label: string;
  onClick: () => void;
}

export interface BannerProps {
  tone?: Tone;
  children: ReactNode;
  action?: BannerAction;
  className?: string;
}

/** Othex UI: a calm full-width notice (card fill, muted text, tone dot). */
export function Banner({ tone = 'info', children, action, className }: BannerProps) {
  return (
    <div
      role={tone === 'warn' ? 'alert' : 'status'}
      data-tone={tone}
      className={cn(
        'flex min-h-[44px] items-center justify-center gap-3 bg-card px-4 py-2 text-sm text-muted-foreground',
        className
      )}
    >
      <ToneDot tone={tone} />
      <span className="min-w-0">{children}</span>
      {action ? (
        <button
          type="button"
          onClick={action.onClick}
          className="min-h-[44px] shrink-0 rounded-[10px] bg-primary px-4 text-sm font-medium text-primary-foreground hover:bg-primary/90 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
        >
          {action.label}
        </button>
      ) : null}
    </div>
  );
}
