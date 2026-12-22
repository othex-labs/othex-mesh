import type { ReactNode } from 'react';

import { Button } from '../../components/ui/button';
import { cn } from '@/lib/utils';

/** A row of 44 px choice chips (one selected). */
export function Chips<T extends string | number>({
  options,
  value,
  onChange,
  label,
  disabled,
  className,
}: {
  options: { value: T; label: string }[];
  value: T | null;
  onChange: (value: T) => void;
  label: string;
  disabled?: boolean;
  /** Replaces the wrapping row, e.g. a 2/3-column grid on phones. */
  className?: string;
}) {
  return (
    <div role="radiogroup" aria-label={label} className={cn('flex flex-wrap gap-2', className)}>
      {options.map((o) => {
        const on = o.value === value;
        return (
          <button
            key={String(o.value)}
            type="button"
            role="radio"
            aria-checked={on}
            disabled={disabled}
            onClick={() => onChange(o.value)}
            className={cn(
              'min-h-[44px] rounded-full px-4 text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50',
              on
                ? 'bg-primary text-primary-foreground'
                : 'bg-surface-2 text-foreground hover:bg-accent'
            )}
          >
            {o.label}
          </button>
        );
      })}
    </div>
  );
}

/** One Save per group, with the error or result line under it. */
export function SaveRow({
  label = 'Save',
  busy,
  dirty,
  disabled,
  onSave,
  message,
  extra,
}: {
  label?: string;
  busy: boolean;
  dirty: boolean;
  disabled?: boolean;
  onSave: () => void;
  message?: string | null;
  extra?: ReactNode;
}) {
  return (
    <div className="space-y-1 pt-2">
      <div className="flex flex-wrap gap-2">
        <Button
          type="button"
          className="min-h-[44px] font-normal disabled:opacity-40"
          disabled={busy || !dirty || disabled}
          onClick={onSave}
        >
          {busy ? 'Saving...' : label}
        </Button>
        {extra}
      </div>
      {message ? (
        <p role="status" className="text-xs text-muted-foreground">
          {message}
        </p>
      ) : !dirty ? (
        <p className="text-xs text-muted-foreground">No changes to save.</p>
      ) : null}
    </div>
  );
}

/** "Inactive while the radio is protected" in place of a control that does nothing. */
export function Inactive({ name, reason }: { name: string; reason: string }) {
  return (
    <div className="py-1.5" data-testid="othex-radio-inactive">
      <p className="text-sm text-foreground opacity-60">{name}</p>
      <p className="text-xs text-muted-foreground">{reason}</p>
    </div>
  );
}

export const PROTECTED_INACTIVE = 'Inactive while the radio is protected.';

/** Small gray hint text. */
export function Hint({ children }: { children: ReactNode }) {
  return <p className="text-xs text-muted-foreground">{children}</p>;
}

/** The last read of the settings failed. The ones shown may be old: saves wait for a read. */
export function UnreadNote({
  reason,
  shown,
  onRetry,
}: {
  reason: string;
  /** Are settings from an earlier read on the page? */
  shown: boolean;
  onRetry: () => void;
}) {
  return (
    <div className="space-y-2" role="status" data-testid="othex-settings-unread">
      <p className="break-words text-sm text-muted-foreground">
        {reason}
        {shown &&
          ' The settings below may be old, so they cannot be changed until the radio is read again.'}
      </p>
      <Button variant="secondary" className="min-h-[44px] font-normal" onClick={onRetry}>
        Read again
      </Button>
    </div>
  );
}
