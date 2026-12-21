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

/**
 * Othex bot: a row of jump chips. Tapping one opens that section (closing the
 * others) and scrolls to it. The open section's chip is marked current.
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
  return (
    <nav aria-label="Jump to a section" className={cn('-mx-4 overflow-x-auto px-4', className)}>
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
  );
}
