import { useState } from 'react';
import { ChevronDown } from 'lucide-react';
import { THEMES, getSavedTheme, applyTheme } from '../../utils/theme';
import { OTHEX_MAIN_THEME_IDS } from '../../othex/theme';
import { cn } from '@/lib/utils';

/** 3x2 grid of colored dots previewing a theme's palette. */
function ThemeSwatch({ colors }: { colors: readonly string[] }) {
  return (
    <div className="grid grid-cols-3 gap-[3px]" aria-hidden="true">
      {colors.map((c, i) => (
        <div key={i} className="w-3 h-3 rounded-full" style={{ backgroundColor: c }} />
      ))}
    </div>
  );
}

// Othex: Othex, Othex light and Follow system up front; the upstream themes wait
// behind "Other themes".
const MAIN_THEMES = OTHEX_MAIN_THEME_IDS.map((id) => THEMES.find((t) => t.id === id)).filter(
  (t): t is (typeof THEMES)[number] => t !== undefined
);
const OTHER_THEMES = THEMES.filter((t) => !OTHEX_MAIN_THEME_IDS.includes(t.id));

export function ThemeSelector() {
  const [current, setCurrent] = useState(getSavedTheme);
  const [showOthers, setShowOthers] = useState(
    () => !OTHEX_MAIN_THEME_IDS.includes(getSavedTheme())
  );

  const handleChange = (themeId: string) => {
    setCurrent(themeId);
    applyTheme(themeId);
  };

  const option = (theme: (typeof THEMES)[number]) => (
    <label
      key={theme.id}
      className={cn(
        'flex min-h-[44px] items-center gap-2 rounded-[10px] px-3 py-2 cursor-pointer transition-colors focus-within:ring-2 focus-within:ring-ring md:w-full',
        current === theme.id ? 'bg-accent text-foreground' : 'hover:bg-accent/50'
      )}
    >
      <input
        type="radio"
        name="theme"
        value={theme.id}
        checked={current === theme.id}
        onChange={() => handleChange(theme.id)}
        className="sr-only"
      />
      <ThemeSwatch colors={theme.swatches} />
      <span className="text-sm whitespace-nowrap">{theme.name}</span>
    </label>
  );

  return (
    <fieldset className="space-y-2">
      <legend className="sr-only">Color theme</legend>
      <div className="flex flex-wrap gap-2 md:grid md:grid-cols-3">{MAIN_THEMES.map(option)}</div>
      <button
        type="button"
        aria-expanded={showOthers}
        onClick={() => setShowOthers((v) => !v)}
        className="inline-flex min-h-[44px] items-center gap-2 rounded-[10px] px-3 text-sm text-muted-foreground hover:bg-accent/50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
      >
        <ChevronDown
          className={cn('h-4 w-4 transition-transform', showOthers && 'rotate-180')}
          aria-hidden="true"
        />
        Other themes
      </button>
      {showOthers && (
        <div className="flex flex-wrap gap-2 md:grid md:grid-cols-4">
          {OTHER_THEMES.map(option)}
        </div>
      )}
    </fieldset>
  );
}
