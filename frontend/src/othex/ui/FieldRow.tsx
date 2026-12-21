import type { ReactNode } from 'react';

import { cn } from '@/lib/utils';

export interface FieldRowProps {
  /** The field's name. */
  label: ReactNode;
  /** Small gray explanation under the name. */
  hint?: ReactNode;
  /** id of the input, so tapping the label focuses it. */
  htmlFor?: string;
  /** 'stack' puts the control under the label (phones, long inputs); 'inline' on the right. */
  layout?: 'stack' | 'inline';
  /** Plain-words problem with the value, shown under the control. */
  error?: ReactNode;
  children: ReactNode;
  className?: string;
}

/** Othex UI: a labelled control with a gray hint. */
export function FieldRow({
  label,
  hint,
  htmlFor,
  layout = 'stack',
  error,
  children,
  className,
}: FieldRowProps) {
  const head = (
    <div className="min-w-0 flex-1">
      <label htmlFor={htmlFor} className="block text-sm text-foreground">
        {label}
      </label>
      {hint ? <div className="text-xs text-muted-foreground">{hint}</div> : null}
    </div>
  );
  return (
    <div className={cn('py-1.5', className)}>
      {layout === 'inline' ? (
        <div className="flex min-h-[44px] items-center gap-3">
          {head}
          <div className="shrink-0">{children}</div>
        </div>
      ) : (
        <div className="flex flex-col gap-1.5">
          {head}
          {children}
        </div>
      )}
      {error ? (
        <p role="alert" className="mt-1 text-xs text-muted-foreground">
          {error}
        </p>
      ) : null}
    </div>
  );
}
