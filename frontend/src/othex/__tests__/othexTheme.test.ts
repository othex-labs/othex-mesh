import { beforeEach, describe, expect, it } from 'vitest';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';

import { THEMES, applyTheme, getSavedTheme } from '../../utils/theme';
import { OTHEX_THEME_ID } from '../theme';

describe('Othex theme', () => {
  beforeEach(() => {
    localStorage.clear();
    delete document.documentElement.dataset.theme;
  });

  it('is listed first and is the default', () => {
    expect(THEMES[0].id).toBe(OTHEX_THEME_ID);
    expect(getSavedTheme()).toBe(OTHEX_THEME_ID);
  });

  it('applies through the theme system and sets the near-black meta color', () => {
    const meta = document.createElement('meta');
    meta.setAttribute('name', 'theme-color');
    document.head.appendChild(meta);
    applyTheme(getSavedTheme());
    expect(document.documentElement.dataset.theme).toBe('othex');
    expect(meta.getAttribute('content')).toBe('#0C0C0E');
    meta.remove();
  });

  it('keeps an explicit upstream choice', () => {
    localStorage.setItem('remoteterm-theme', 'original');
    expect(getSavedTheme()).toBe('original');
  });

  it('defines Othex colors, caps weights at 500 and hides decorative borders', () => {
    const css = readFileSync(resolve(__dirname, '../othex-theme.css'), 'utf8');
    expect(css).toContain("[data-theme='othex']");
    expect(css).toMatch(/--foreground: 240 3% 60%/); // #96969c
    expect(css).toMatch(/--muted-foreground: 240 3% 54%/); // #85858c
    expect(css).toMatch(/--othex-button: 189 48% 17%/); // #173b41
    expect(css).toMatch(/--othex-button-foreground: 187 45% 69%/); // #8ccbd3
    expect(css).toMatch(/--border: 240 8% 5%/); // same as --background
    expect(css).toMatch(/\.font-bold[\s\S]*font-weight: 500 !important/);
    expect(css).not.toMatch(/font-weight:\s*(600|700|800|900|bold)/);
  });
});
