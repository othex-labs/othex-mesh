import type { ReactNode } from 'react';

import { cn } from '@/lib/utils';

export interface PageHeaderProps {
  /** Page title. One line by default: long titles are cut with an ellipsis. */
  title: string;
  /** A short line under the title; wraps to two lines at most on narrow screens. */
  summary?: ReactNode;
  /** Buttons on the right. */
  actions?: ReactNode;
  /** Optional glyph before the title. */
  icon?: ReactNode;
  /**
   * Drop the header's own side padding, for pages whose parent already sets the
   * page gutter, so the title lines up with the content below it.
   */
  flush?: boolean;
  /**
   * Let a long title (a node name, for example) take two lines before it is cut,
   * so the full name stays readable next to the action buttons.
   */
  wrapTitle?: boolean;
  className?: string;
}

/** Othex UI: page title (one line), summary (up to two lines) and actions. */
export function PageHeader({
  title,
  summary,
  actions,
  icon,
  flush = false,
  wrapTitle = false,
  className,
}: PageHeaderProps) {
  return (
    <header
      className={cn(
        'flex min-h-[44px] items-center gap-3 py-2',
        flush ? 'px-0' : 'px-4',
        className
      )}
    >
      {icon ? (
        <span aria-hidden="true" className="shrink-0 text-muted-foreground">
          {icon}
        </span>
      ) : null}
      <div className="min-w-0 flex-1">
        <h1
          title={title}
          className={cn(
            'text-lg font-medium leading-tight text-foreground',
            wrapTitle ? 'line-clamp-2 break-words' : 'truncate whitespace-nowrap'
          )}
        >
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
