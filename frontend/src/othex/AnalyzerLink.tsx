import type { ReactNode } from 'react';
import { ExternalLink } from 'lucide-react';

import { cn } from '@/lib/utils';

/**
 * 1.2.0: the one look for links to the public mesh analyzer: 14 px text and icon,
 * a 44 px target, a new tab, no referrer. Callers show it only while lookups are on.
 */
export function AnalyzerLink({
  href,
  children = 'Open in mesh analyzer',
  className,
  testId,
  title,
}: {
  href: string;
  children?: ReactNode;
  className?: string;
  testId?: string;
  /** Hover text, for an icon-only link whose words are screen-reader only. */
  title?: string;
}) {
  return (
    <a
      href={href}
      target="_blank"
      rel="noopener noreferrer"
      data-testid={testId}
      title={title}
      className={cn(
        'inline-flex min-h-[44px] items-center gap-1 text-sm text-primary underline-offset-2 hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring',
        className
      )}
    >
      {children}
      <ExternalLink className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
    </a>
  );
}
