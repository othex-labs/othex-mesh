import { useId } from 'react';
import { ChevronDown } from 'lucide-react';

import { cn } from '@/lib/utils';

import { navigateFromLayer } from './backClose';
import { getOthexRoute, openOthexPage } from './navStore';
import { radioCardState, type CardRadio } from './radio/RadioCard';
import { hasManyRadios, isStarting, setChosenRadio, type OthexRadio } from './radioChoice';
import { ToneDot } from './ui';
import { useChosenRadio, useRadios } from './useRadios';

const AUTO = 'auto';
/** Up to here the radios show side by side; more become one list. */
const MAX_BUTTONS = 6;

/** "Roof radio" or "Roof radio (offline)": the label its owner gave it. */
export function radioOptionLabel(r: OthexRadio): string {
  if (isStarting(r)) return `${r.label} (starting)`;
  return r.online ? r.label : `${r.label} (offline)`;
}

/** An offline radio cannot be picked for sending; one that is starting can. */
export function canPickRadio(r: OthexRadio, chosen: number | null): boolean {
  return r.online || isStarting(r) || r.id === chosen;
}

/**
 * The radio the status bar speaks for when it is not the main one (picked here or
 * under the message box); null means the main radio, as with a single radio.
 */
export function useHeaderRadio(): CardRadio | null {
  const radios = useRadios();
  const chosen = useChosenRadio();
  if (!hasManyRadios(radios) || chosen === null) return null;
  const picked = radios?.radios.find((r) => r.id === chosen);
  return picked && !picked.is_primary ? picked : null;
}

/** Pure: another radio's state, in the words the status bar uses for the main one. */
export function headerRadioState(
  r: CardRadio
): 'connected' | 'initializing' | 'connecting' | 'paused' | 'disconnected' {
  if (isStarting(r)) return 'initializing';
  if (r.online) return 'connected';
  if (!r.enabled) return 'paused';
  return r.connecting ? 'connecting' : 'disconnected';
}

/**
 * Othex: the radio switcher in the status bar and the menu. It is the same choice as
 * "Send with" under the message box, for any number of radios under their own labels.
 * The label shown is ours; the real select lies over it, so phones open their own list.
 */
export function HeaderRadioSwitcher({
  className,
  onNavigate,
}: {
  className?: string;
  /** Closes the menu it is in when the pick opens a page. */
  onNavigate?: () => void;
}) {
  const radios = useRadios();
  const chosen = useChosenRadio();
  if (!radios || !hasManyRadios(radios)) return null;
  const picked = radios.radios.find((r) => r.id === chosen) ?? null;

  const pick = (value: string) => {
    const id = value === AUTO ? null : Number(value);
    // Radio controls on screen follow the switch; with Auto they stay on the radio shown
    const route = getOthexRoute();
    const show = id ?? (route?.arg ? null : (picked?.id ?? null));
    if (show !== null && route?.page === 'radio') {
      navigateFromLayer(() => openOthexPage({ page: 'radio', arg: String(show) }));
      onNavigate?.();
    }
    setChosenRadio(id);
  };

  return (
    <div
      className={cn(
        'relative flex min-h-[44px] min-w-0 items-center gap-1 rounded-[10px] px-2 text-foreground transition-colors hover:bg-accent focus-within:ring-2 focus-within:ring-ring',
        className
      )}
      data-testid="othex-header-radio"
    >
      <span className="min-w-0 truncate text-xs" aria-hidden="true">
        {picked ? picked.label : 'Auto'}
      </span>
      <ChevronDown className="h-3.5 w-3.5 shrink-0 text-muted-foreground" aria-hidden="true" />
      <select
        aria-label="Radio"
        title={picked ? picked.label : 'Best radio (auto)'}
        value={picked ? String(picked.id) : AUTO}
        onChange={(e) => pick(e.target.value)}
        className="absolute inset-0 h-full w-full cursor-pointer bg-background text-sm text-foreground opacity-0"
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

/**
 * Othex: which radio a page shows (Radio controls). Does not change which radio sends.
 * Hidden while the profile has one radio.
 */
export function PageRadioSwitcher({
  radios,
  value,
  onChange,
}: {
  radios: CardRadio[];
  value: number | null;
  onChange: (id: number) => void;
}) {
  const id = useId();
  if (radios.length < 2) return null;
  if (radios.length > MAX_BUTTONS) {
    return (
      <div className="flex items-center gap-3" data-testid="othex-page-radio">
        <label htmlFor={id} className="shrink-0 text-sm text-muted-foreground">
          Radio
        </label>
        <select
          id={id}
          value={value === null ? '' : String(value)}
          onChange={(e) => onChange(Number(e.target.value))}
          className="h-11 min-w-0 flex-1 rounded-[10px] bg-surface-2 px-3 text-sm text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
        >
          {radios.map((r) => (
            <option key={r.id} value={String(r.id)}>
              {radioOptionLabel(r)}
            </option>
          ))}
        </select>
      </div>
    );
  }
  return (
    <div
      role="radiogroup"
      aria-label="Radio"
      className="flex flex-wrap gap-2"
      data-testid="othex-page-radio"
    >
      {radios.map((r) => {
        const on = r.id === value;
        return (
          <button
            key={r.id}
            type="button"
            role="radio"
            aria-checked={on}
            onClick={() => onChange(r.id)}
            className={cn(
              'inline-flex min-h-[44px] min-w-0 max-w-full items-center gap-2 rounded-full px-4 text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring',
              on
                ? 'bg-primary text-primary-foreground'
                : 'bg-surface-2 text-foreground hover:bg-accent'
            )}
          >
            <ToneDot tone={radioCardState(r).tone} />
            <span className="min-w-0 truncate">{radioOptionLabel(r)}</span>
          </button>
        );
      })}
    </div>
  );
}
