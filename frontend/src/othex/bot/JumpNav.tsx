import { useCallback, useEffect, useRef, useState } from 'react';
import { ChevronRight } from 'lucide-react';
import { cn } from '@/lib/utils';

export interface JumpItem {
  id: string;
  label: string;
}

/** Scroll a section (by its data-section-id) to the top of the view. */
export function scrollToSection(id: string): void {
  if (typeof document === 'undefined') return;
  const run = () => {
    const el = document.querySelector<HTMLElement>(`[data-section-id="${id}"]`);
    if (!el || typeof el.scrollIntoView !== 'function') return;
    const reduce =
      typeof window.matchMedia === 'function' &&
      window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    el.scrollIntoView({ block: 'start', behavior: reduce ? 'auto' : 'smooth' });
  };
  if (typeof window.requestAnimationFrame === 'function') window.requestAnimationFrame(run);
  else run();
}

/** True while a sideways-scrolling row still hides chips on its right. */
export function hasMoreRight(el: Pick<HTMLElement, 'scrollLeft' | 'clientWidth' | 'scrollWidth'>) {
  return el.scrollLeft + el.clientWidth < el.scrollWidth - 1;
}

/**
 * Where to scroll a row so `chip` sits in view (centered when it can be).
 * Sideways only, so it never fights the page scroll to the section.
 */
export function chipScrollLeft(
  row: Pick<HTMLElement, 'clientWidth' | 'scrollWidth'>,
  chip: Pick<HTMLElement, 'offsetLeft' | 'offsetWidth'>
): number {
  const max = Math.max(0, row.scrollWidth - row.clientWidth);
  const centered = chip.offsetLeft - (row.clientWidth - chip.offsetWidth) / 2;
  return Math.min(max, Math.max(0, Math.round(centered)));
}

/**
 * Othex bot: a row of jump chips. Tapping one opens that section (closing the
 * others) and scrolls to it. The open section's chip is marked current and
 * scrolled into view; a fade with an arrow shows when more chips sit off to the
 * right (Othex 1.2.0).
 */
export function JumpNav({
  items,
  openId,
  onJump,
  className,
}: {
  items: readonly JumpItem[];
  openId: string | null;
  onJump: (id: string) => void;
  className?: string;
}) {
  const rowRef = useRef<HTMLElement>(null);
  const [more, setMore] = useState(false);

  const measure = useCallback(() => {
    const row = rowRef.current;
    if (row) setMore(hasMoreRight(row));
  }, []);

  useEffect(() => {
    measure();
    const row = rowRef.current;
    if (!row || typeof ResizeObserver === 'undefined') return;
    const ro = new ResizeObserver(measure);
    ro.observe(row);
    return () => ro.disconnect();
  }, [measure]);

  useEffect(() => {
    const row = rowRef.current;
    if (!row || !openId) return;
    const chip = row.querySelector<HTMLElement>('[aria-current="true"]');
    if (!chip || typeof row.scrollTo !== 'function') return;
    row.scrollTo({ left: chipScrollLeft(row, chip), behavior: 'auto' });
    measure();
  }, [openId, measure]);

  return (
    <div className={cn('relative -mx-4', className)}>
      <nav
        ref={rowRef}
        aria-label="Jump to a section"
        className="overflow-x-auto px-4"
        onScroll={measure}
      >
        <ul className="flex w-max gap-2 py-1">
          {items.map((item) => {
            const current = item.id === openId;
            return (
              <li key={item.id}>
                <button
                  type="button"
                  aria-current={current ? 'true' : undefined}
                  onClick={() => onJump(item.id)}
                  className={cn(
                    'min-h-[44px] whitespace-nowrap rounded-full px-4 text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring',
                    current
                      ? 'bg-primary text-primary-foreground'
                      : 'bg-card text-muted-foreground hover:text-foreground'
                  )}
                >
                  {item.label}
                </button>
              </li>
            );
          })}
        </ul>
      </nav>
      {more ? (
        <div
          aria-hidden="true"
          data-testid="bot-jump-more"
          className="pointer-events-none absolute inset-y-0 right-0 flex w-12 items-center justify-end bg-gradient-to-l from-background via-background/80 to-transparent pr-1"
        >
          <ChevronRight className="h-4 w-4 text-muted-foreground" />
        </div>
      ) : null}
    </div>
  );
}
