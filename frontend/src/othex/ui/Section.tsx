import {
  createContext,
  useCallback,
  useContext,
  useId,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from 'react';
import { ChevronDown } from 'lucide-react';

import { cn } from '@/lib/utils';

interface SectionGroupValue {
  openId: string | null;
  setOpenId: (id: string | null) => void;
  /** First defaultOpen section claims the group once, on mount. */
  claimDefault: (id: string) => boolean;
}

const SectionGroupContext = createContext<SectionGroupValue | null>(null);

export interface SectionGroupProps {
  /** Open this section first (otherwise the first Section with defaultOpen). */
  defaultOpenId?: string | null;
  /** Controlled open section. */
  openId?: string | null;
  onOpenChange?: (id: string | null) => void;
  children: ReactNode;
  className?: string;
}

/** Othex UI: wraps Sections so only one is open at a time. */
export function SectionGroup({
  defaultOpenId = null,
  openId: controlledOpenId,
  onOpenChange,
  children,
  className,
}: SectionGroupProps) {
  const [innerOpenId, setInnerOpenId] = useState<string | null>(defaultOpenId);
  const claimed = useRef(defaultOpenId !== null || controlledOpenId !== undefined);
  const openId = controlledOpenId !== undefined ? controlledOpenId : innerOpenId;
  const setOpenId = useCallback(
    (id: string | null) => {
      if (controlledOpenId === undefined) setInnerOpenId(id);
      onOpenChange?.(id);
    },
    [controlledOpenId, onOpenChange]
  );
  const claimDefault = useCallback((id: string) => {
    if (claimed.current) return false;
    claimed.current = true;
    setInnerOpenId(id);
    return true;
  }, []);
  const value = useMemo(
    () => ({ openId, setOpenId, claimDefault }),
    [openId, setOpenId, claimDefault]
  );
  return (
    <SectionGroupContext.Provider value={value}>
      <div className={cn('flex flex-col gap-2', className)}>{children}</div>
    </SectionGroupContext.Provider>
  );
}

export interface SectionProps {
  title: ReactNode;
  /** Shown under the title while the section is closed; wraps to two lines at most. */
  summary?: ReactNode;
  /** Stable id; inside a SectionGroup it decides which one is open. */
  id?: string;
  defaultOpen?: boolean;
  /** Controlled open state (outside a group). */
  open?: boolean;
  onOpenChange?: (open: boolean) => void;
  icon?: ReactNode;
  children: ReactNode;
  className?: string;
}

/** Othex UI: a collapsible section with a 44 px header row and a chevron. */
export function Section({
  title,
  summary,
  id,
  defaultOpen = false,
  open: controlledOpen,
  onOpenChange,
  icon,
  children,
  className,
}: SectionProps) {
  const group = useContext(SectionGroupContext);
  const autoId = useId();
  const sectionId = id ?? autoId;
  const [innerOpen, setInnerOpen] = useState(defaultOpen);

  // Inside a group, the first defaultOpen section opens itself once (before paint).
  const claimDefault = group?.claimDefault;
  useLayoutEffect(() => {
    if (claimDefault && defaultOpen) claimDefault(sectionId);
    // Only on mount: later changes to defaultOpen never reopen a section.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  let isOpen: boolean;
  if (group) isOpen = group.openId === sectionId;
  else if (controlledOpen !== undefined) isOpen = controlledOpen;
  else isOpen = innerOpen;

  const toggle = () => {
    const next = !isOpen;
    if (group) group.setOpenId(next ? sectionId : null);
    else if (controlledOpen === undefined) setInnerOpen(next);
    onOpenChange?.(next);
  };

  const panelId = `${autoId}-panel`;
  const showSummary = !isOpen && Boolean(summary);
  return (
    <section
      data-section-id={sectionId}
      data-open={isOpen ? 'true' : 'false'}
      className={cn('rounded-[10px] bg-card', className)}
    >
      <button
        type="button"
        aria-expanded={isOpen}
        aria-controls={panelId}
        onClick={toggle}
        className={cn(
          'flex min-h-[44px] w-full gap-3 rounded-[10px] px-4 py-2 text-left hover:bg-accent/60 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring',
          // With a summary that may wrap, the icon and chevron stay level with the title.
          showSummary ? 'items-start' : 'items-center'
        )}
      >
        {icon ? (
          <span
            aria-hidden="true"
            className={cn('shrink-0 text-muted-foreground', showSummary && 'mt-0.5')}
          >
            {icon}
          </span>
        ) : null}
        <span className="min-w-0 flex-1">
          <span className="block truncate text-sm font-medium text-foreground">{title}</span>
          {showSummary ? (
            <span className="line-clamp-2 text-xs text-muted-foreground">{summary}</span>
          ) : null}
        </span>
        <ChevronDown
          aria-hidden="true"
          className={cn(
            'h-4 w-4 shrink-0 text-muted-foreground transition-transform motion-reduce:transition-none',
            showSummary && 'mt-0.5',
            isOpen && 'rotate-180'
          )}
        />
      </button>
      {isOpen ? (
        <div id={panelId} role="region" className="px-4 pb-4 pt-1">
          {children}
        </div>
      ) : null}
    </section>
  );
}
