import { readdirSync, readFileSync, statSync } from 'node:fs';
import { join, relative, resolve } from 'node:path';
import { describe, expect, it } from 'vitest';

// Tailwind compiles only class names it can read whole in the app source (tests are
// left out of its scan on purpose), so a variant glued on at run time, such as
// `${WIDE}:flex`, ships with no CSS behind it. 1.2.0 lost the desktop packet filters
// that way.
const SRC = resolve(__dirname, '..');
// What may follow a variant: an optional `!` or `-`, then an arbitrary `[...]` class,
// a one-word utility, or any hyphenated utility. Plain words that are not utilities
// (`:ab` in a React key) are left alone.
const CLASS_AFTER_VARIANT = String.raw`!?-?(?:\[|(?:hidden|flex|block|inline|grid|contents|table|flow-root|visible|invisible|collapse|static|fixed|absolute|relative|sticky|truncate|underline|overline|italic|uppercase|lowercase|capitalize|grow|shrink|border|rounded|shadow|outline|ring|blur|transition|transform|isolate|container|antialiased)(?!\w)|[a-z]+-[\w[\]/.%-]+)`;
const VARIANT_BUILT_AT_RUN_TIME = [
  // `${WIDE}:flex` and `[${QUERY}]:hidden`
  new RegExp(String.raw`\$\{[^}]*\}\]?:` + CLASS_AFTER_VARIANT),
  // WIDE + ':flex' and variant + ':' + cls
  /\+\s*['"`]:/,
  // 'md:' + cls and ':' + cls
  /['"`][\w@[\]()&>.,=-]*:['"`]\s*\+/,
  // [WIDE, 'flex'].join(':')
  /\.join\(\s*['"`]:['"`]\s*\)/,
];

function builtAtRunTime(line: string): boolean {
  return VARIANT_BUILT_AT_RUN_TIME.some((pattern) => pattern.test(line));
}

function appSources(dir: string): string[] {
  return readdirSync(dir).flatMap((name) => {
    const path = join(dir, name);
    if (statSync(path).isDirectory()) {
      return name === 'test' || name === '__tests__' ? [] : appSources(path);
    }
    return /\.(ts|tsx)$/.test(name) && !/\.test\.tsx?$/.test(name) ? [path] : [];
  });
}

describe('Tailwind class names', () => {
  it('are never built from a variant constant at run time', () => {
    const offenders = appSources(SRC).flatMap((path) =>
      readFileSync(path, 'utf8')
        .split('\n')
        .map((line, index) => ({ line, index }))
        .filter(({ line }) => builtAtRunTime(line))
        .map(({ line, index }) => `${relative(SRC, path)}:${index + 1}: ${line.trim()}`)
    );
    expect(offenders).toEqual([]);
  });

  it.each([
    "cn('hidden px-4', `${WIDE}:flex`)",
    '`[${QUERY}]:hidden`',
    'className={`${WIDE}:truncate`}',
    '`${WIDE}:visible`',
    '`${WIDE}:relative`',
    '`${WIDE}:shrink`',
    '`${WIDE}:border`',
    '`${WIDE}:grid-cols-2`',
    '`${WIDE}:!px-2`',
    '`${WIDE}:-mt-1`',
    '`${WIDE}:[mask:none]`',
    "WIDE + ':flex'",
    "variant + ':' + cls",
    "'md:' + cls",
    "[WIDE, 'flex'].join(':')",
  ])('flags a variant built at run time: %s', (line) => {
    expect(builtAtRunTime(line)).toBe(true);
  });

  it.each([
    'key={`arrow:${link.key}:ab`}',
    'key={`arrow:${link.key}:ba`}',
    '`${hours}:${minutes}`',
    '`${host}:8080`',
    '`${name}: ${text}`',
    "'Error: ' + message",
    "cn('hidden md:flex', open && 'lg:w-1/2')",
    "'[@media(min-width:960px)_and_(min-height:500px)]:hidden'",
  ])('leaves ordinary text alone: %s', (line) => {
    expect(builtAtRunTime(line)).toBe(false);
  });

  it('keeps test files out of the Tailwind scan so they cannot hide a missing class', () => {
    const config = readFileSync(resolve(__dirname, '../../tailwind.config.js'), 'utf8');
    expect(config).toContain('"!./src/test/**"');
    expect(config).toContain('"!./src/**/__tests__/**"');
    expect(config).toContain('"!./src/**/*.test.{ts,tsx}"');
  });
});
