import { describe, expect, it } from 'vitest';

import {
  OTHEX_LIGHT_THEME_ID,
  OTHEX_MAIN_THEME_IDS,
  OTHEX_THEME_ID,
  isLightTheme,
  nextToggleTheme,
} from '../theme';
import { THEMES } from '../../utils/theme';

describe('Othex theme toggle', () => {
  it('switches between Othex dark and Othex light', () => {
    expect(nextToggleTheme(OTHEX_THEME_ID)).toBe(OTHEX_LIGHT_THEME_ID);
    expect(nextToggleTheme(OTHEX_LIGHT_THEME_ID)).toBe(OTHEX_THEME_ID);
  });

  it('any other light theme goes to Othex dark, any dark one to Othex light', () => {
    expect(nextToggleTheme('light')).toBe(OTHEX_THEME_ID);
    expect(nextToggleTheme('paper-grove')).toBe(OTHEX_THEME_ID);
    expect(nextToggleTheme('cyberpunk')).toBe(OTHEX_LIGHT_THEME_ID);
    expect(isLightTheme(OTHEX_LIGHT_THEME_ID)).toBe(true);
    expect(isLightTheme(OTHEX_THEME_ID)).toBe(false);
  });

  it('Othex light is a registered theme and one of the three main choices', () => {
    const light = THEMES.find((t) => t.id === OTHEX_LIGHT_THEME_ID);
    expect(light?.name).toBe('Othex light');
    expect(OTHEX_MAIN_THEME_IDS).toEqual(['othex', 'othex-light', 'follow-os']);
  });
});
