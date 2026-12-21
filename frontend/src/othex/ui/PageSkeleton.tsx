import { cn } from '@/lib/utils';

export interface PageSkeletonProps {
  /** Number of placeholder rows. */
  rows?: number;
  /** Read by screen readers. */
  label?: string;
  /** Show a header-sized bar on top. */
  header?: boolean;
  className?: string;
}

const WIDTHS = ['w-11/12', 'w-9/12', 'w-10/12', 'w-8/12', 'w-7/12'];

/** Othex UI: calm pulsing placeholder rows while a page loads (no shimmer). */
export function PageSkeleton({
  rows = 5,
  label = 'Loading',
  header = true,
  className,
}: PageSkeletonProps) {
  return (
    <div
      role="status"
      aria-busy="true"
      aria-live="polite"
      className={cn('flex flex-col gap-3 p-4', className)}
    >
      <span className="sr-only">{label}</span>
      {header ? (
        <div aria-hidden="true" className="h-6 w-40 animate-pulse rounded-[10px] bg-muted" />
      ) : null}
      {Array.from({ length: rows }, (_, i) => (
        <div
          key={i}
          aria-hidden="true"
          data-skeleton-row=""
          className={cn('h-11 animate-pulse rounded-[10px] bg-muted', WIDTHS[i % WIDTHS.length])}
        />
      ))}
    </div>
  );
}
