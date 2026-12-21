import { describe, it, expect } from 'vitest';
import { getContactAvatar, readableTextOn } from '../utils/contactAvatar';
import { CONTACT_TYPE_REPEATER, CONTACT_TYPE_ROOM } from '../types';

describe('getContactAvatar', () => {
  it('returns complete avatar info', () => {
    const avatar = getContactAvatar('John Doe', 'abc123def456');
    expect(avatar.text).toBe('JD');
    expect(avatar.background).toMatch(/^hsl\(/);
    expect(['#ffffff', '#000000']).toContain(avatar.textColor);
  });

  it('handles null name', () => {
    const avatar = getContactAvatar(null, 'abc123def456');
    expect(avatar.text).toBe('AB');
  });

  it('returns repeater avatar for type=2', () => {
    const avatar = getContactAvatar('Some Repeater', 'abc123def456', CONTACT_TYPE_REPEATER);
    expect(avatar.text).toBe('🛜');
    expect(avatar.background).toBe('#444444');
    expect(avatar.textColor).toBe('#ffffff');
  });

  it('repeater avatar ignores name', () => {
    const avatar1 = getContactAvatar('🚀 Rocket', 'abc123', CONTACT_TYPE_REPEATER);
    const avatar2 = getContactAvatar(null, 'xyz789', CONTACT_TYPE_REPEATER);
    expect(avatar1.text).toBe('🛜');
    expect(avatar2.text).toBe('🛜');
    expect(avatar1.background).toBe(avatar2.background);
  });

  it('returns room avatar for type=3', () => {
    const avatar = getContactAvatar('Ops Board', 'abc123def456', CONTACT_TYPE_ROOM);
    expect(avatar.text).toBe('🛖');
    expect(avatar.background).toBe('#6b4f2a');
    expect(avatar.textColor).toBe('#ffffff');
  });

  it('non-repeater types use normal avatar', () => {
    const avatar0 = getContactAvatar('John', 'abc123', 0);
    const avatar1 = getContactAvatar('John', 'abc123', 1);
    expect(avatar0.text).toBe('J');
    expect(avatar1.text).toBe('J');
  });

  it('extracts emoji from name', () => {
    const avatar = getContactAvatar('John 🚀 Doe', 'abc123');
    expect(avatar.text).toBe('🚀');
  });

  it('extracts flag emoji', () => {
    const avatar = getContactAvatar('Jason 🇺🇸', 'abc123');
    expect(avatar.text).toBe('🇺🇸');
  });

  it('extracts initials from two-word name', () => {
    const avatar = getContactAvatar('Jane Smith', 'abc123');
    expect(avatar.text).toBe('JS');
  });

  it('extracts single letter from one-word name', () => {
    const avatar = getContactAvatar('Alice', 'abc123');
    expect(avatar.text).toBe('A');
  });

  it('falls back to pubkey prefix for names with no letters', () => {
    const avatar = getContactAvatar('123 456', 'xyz789');
    expect(avatar.text).toBe('XY');
  });

  it('returns consistent colors for same public key', () => {
    const avatar1 = getContactAvatar('A', 'abc123def456');
    const avatar2 = getContactAvatar('B', 'abc123def456');
    expect(avatar1.background).toBe(avatar2.background);
  });

  it('returns different colors for different public keys', () => {
    const avatar1 = getContactAvatar('A', 'abc123def456');
    const avatar2 = getContactAvatar('A', 'xyz789uvw012');
    expect(avatar1.background).not.toBe(avatar2.background);
  });
});

describe('avatar text contrast (Othex)', () => {
  function ratio(h: number, s: number, l: number, white: boolean): number {
    const sat = s / 100;
    const light = l / 100;
    const a = sat * Math.min(light, 1 - light);
    const ch = (n: number) => {
      const k = (n + h / 30) % 12;
      const c = light - a * Math.max(-1, Math.min(k - 3, 9 - k, 1));
      return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
    };
    const lum = 0.2126 * ch(0) + 0.7152 * ch(8) + 0.0722 * ch(4);
    return white ? 1.05 / (lum + 0.05) : (lum + 0.05) / 0.05;
  }

  it('every avatar color gets text with at least 4.5:1 contrast', () => {
    for (let h = 0; h < 360; h += 3)
      for (let s = 50; s < 80; s += 3)
        for (let l = 35; l < 55; l += 2) {
          const white = readableTextOn(h, s, l) === '#ffffff';
          expect(ratio(h, s, l, white)).toBeGreaterThanOrEqual(4.5);
        }
  });

  it('a bright green gets black text, a deep blue white', () => {
    expect(readableTextOn(127, 73, 35)).toBe('#000000'); // #189a27
    expect(readableTextOn(230, 70, 40)).toBe('#ffffff');
  });
});
