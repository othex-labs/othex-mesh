import type { Theme } from '../utils/theme';

/** Othex look: Near-black, soft gray text, deep-teal filled buttons. */
export const OTHEX_THEME_ID = 'othex';
/** Othex light: the same look inverted, deep-teal buttons kept. */
export const OTHEX_LIGHT_THEME_ID = 'othex-light';

export const OTHEX_THEME: Theme = {
  id: OTHEX_THEME_ID,
  name: 'Othex',
  swatches: ['#0C0C0E', '#131315', '#173B41', '#8CCBD3', '#96969C', '#85858C'],
  metaThemeColor: '#0C0C0E',
};

export const OTHEX_LIGHT_THEME: Theme = {
  id: OTHEX_LIGHT_THEME_ID,
  name: 'Othex light',
  swatches: ['#F1F1F3', '#FCFCFD', '#173B41', '#8CCBD3', '#4B4B52', '#64646A'],
  metaThemeColor: '#F1F1F3',
};

/** The themes shown up front; the rest sit behind "Other themes". */
export const OTHEX_MAIN_THEME_IDS: readonly string[] = [
  OTHEX_THEME_ID,
  OTHEX_LIGHT_THEME_ID,
  'follow-os',
];

export function isLightTheme(id: string): boolean {
  return (
    id === OTHEX_LIGHT_THEME_ID ||
    ['light', 'ios', 'paper-grove', 'monochrome', 'windows-95'].includes(id)
  );
}

/** The header toggle: Othex dark <-> Othex light (any light theme goes to dark). */
export function nextToggleTheme(effective: string): string {
  return isLightTheme(effective) ? OTHEX_THEME_ID : OTHEX_LIGHT_THEME_ID;
}
