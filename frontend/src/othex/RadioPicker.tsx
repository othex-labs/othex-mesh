import { useId } from 'react';

import { cn } from '@/lib/utils';

import { hasManyRadios, setChosenRadio } from './radioChoice';
import { canPickRadio, radioOptionLabel } from './RadioSwitcher';
import { useChosenRadio, useRadios } from './useRadios';

const AUTO = 'auto';

/**
 * Othex: send-bar radio choice. Hidden while the profile has one radio.
 * "Best radio (auto)" lets the server pick: the radio with the freshest path for a
 * direct message, the best online radio for a channel.
 */
export function RadioPicker({
  className,
  compact = false,
}: {
  className?: string;
  /** Under the composer: the label is for screen readers, the select reads as text. */
  compact?: boolean;
}) {
  const radios = useRadios();
  const chosen = useChosenRadio();
  const id = useId();

  if (!radios || !hasManyRadios(radios)) return null;

  const value = chosen === null ? AUTO : String(chosen);

  return (
    <div className={cn('flex items-center gap-2 text-sm text-muted-foreground', className)}>
      <label htmlFor={id} className={compact ? 'sr-only' : 'shrink-0'}>
        Send with
      </label>
      <select
        id={id}
        value={value}
        onChange={(e) => setChosenRadio(e.target.value === AUTO ? null : Number(e.target.value))}
        className={cn(
          'min-h-[44px] min-w-0 max-w-full rounded-md px-3 text-sm text-foreground',
          compact ? '-mx-2 bg-transparent px-2 text-[0.8125rem] hover:bg-muted' : 'bg-background',
          'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring'
        )}
      >
        <option value={AUTO}>Best radio (auto)</option>
        {radios.radios.map((r) => (
          <option key={r.id} value={String(r.id)} disabled={!canPickRadio(r, chosen)}>
            {radioOptionLabel(r)}
          </option>
        ))}
      </select>
    </div>
  );
}

export default RadioPicker;
