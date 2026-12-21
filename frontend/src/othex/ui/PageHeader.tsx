import type { ReactNode } from 'react';

import { cn } from '@/lib/utils';

export interface PageHeaderProps {
  /** Page title. Never wraps: long titles are cut with an ellipsis. */
  title: string;
  /** A short line under the title; wraps to two lines at most on narrow screens. */
  summary?: ReactNode;
  /** Buttons on the right. */
  actions?: ReactNode;
  /** Optional glyph before the title. */
  icon?: ReactNode;
  className?: string;
}

/** Othex UI: page title (one line), summary (up to two lines) and actions. */
export function PageHeader({ title, summary, actions, icon, className }: PageHeaderProps) {
  return (
    <header className={cn('flex min-h-[44px] items-center gap-3 px-4 py-2', className)}>
      {icon ? (
        <span aria-hidden="true" className="shrink-0 text-muted-foreground">
          {icon}
        </span>
      ) : null}
      <div className="min-w-0 flex-1">
        <h1 className="truncate whitespace-nowrap text-lg font-medium leading-tight text-foreground">
          {title}
        </h1>
        {summary ? (
          <p className="line-clamp-2 text-sm leading-snug text-muted-foreground">{summary}</p>
        ) : null}
      </div>
      {actions ? <div className="flex shrink-0 items-center gap-2">{actions}</div> : null}
    </header>
  );
}
