import type { ReactNode } from 'react';

import { cn } from '@/lib/utils';

export interface EmptyStateProps {
  /** A glyph, e.g. a lucide icon at h-8 w-8. */
  icon?: ReactNode;
  /** One line that says what is empty and why. */
  text: ReactNode;
  /** A button or link, e.g. "Add a channel". */
  action?: ReactNode;
  className?: string;
}

/** Othex UI: glyph, one line, optional action. */
export function EmptyState({ icon, text, action, className }: EmptyStateProps) {
  return (
    <div
      className={cn(
        'flex flex-col items-center justify-center gap-3 px-6 py-10 text-center text-muted-foreground',
        className
      )}
    >
      {icon ? (
        <span aria-hidden="true" className="text-muted-foreground/70">
          {icon}
        </span>
      ) : null}
      <p className="max-w-sm text-sm">{text}</p>
      {action}
    </div>
  );
}
