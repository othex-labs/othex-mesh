import { useId, type ReactNode } from 'react';

import { cn } from '@/lib/utils';
import { Switch } from './Switch';

export interface SwitchRowProps {
  /** The setting's name. */
  name: ReactNode;
  /** Small gray explanation under the name. */
  hint?: ReactNode;
  checked: boolean;
  onCheckedChange: (checked: boolean) => void;
  disabled?: boolean;
  className?: string;
}

/** Othex UI: name, gray hint under it, switch on the right; a 44 px row. */
export function SwitchRow({
  name,
  hint,
  checked,
  onCheckedChange,
  disabled,
  className,
}: SwitchRowProps) {
  const id = useId();
  const nameId = `${id}-name`;
  const hintId = `${id}-hint`;
  return (
    <div
      className={cn(
        'flex min-h-[44px] items-center gap-3 py-1.5',
        disabled ? 'cursor-not-allowed' : 'cursor-pointer',
        className
      )}
      onClick={(e) => {
        if (disabled) return;
        // The switch handles its own clicks; the rest of the row toggles too.
        if ((e.target as HTMLElement).closest('[role="switch"]')) return;
        onCheckedChange(!checked);
      }}
    >
      <div className="min-w-0 flex-1">
        <div id={nameId} className="text-sm text-foreground">
          {name}
        </div>
        {hint ? (
          <div id={hintId} className="text-xs text-muted-foreground">
            {hint}
          </div>
        ) : null}
      </div>
      <Switch
        checked={checked}
        onCheckedChange={onCheckedChange}
        disabled={disabled}
        aria-labelledby={nameId}
        aria-describedby={hint ? hintId : undefined}
      />
    </div>
  );
}
